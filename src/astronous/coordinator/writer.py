"""One thread that makes every change, in groups, and one that copies the log to the disk.

It knows nothing about what is written. A command is a function of the write connection; it must not block.
"""

import sqlite3
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass
from queue import Empty, SimpleQueue
from typing import Any, TypeVar

from astronous.coordinator.database import Database, checkpoint, connect
from astronous.coordinator.errors import StorageError

Result = TypeVar("Result")
Command = Callable[[sqlite3.Connection], Result]

GROUP = 64
CHECKPOINT_EVERY_S = 1.0
_RETRY_S = 0.005
_DURABLE_WITHIN_S = 30.0
_DISK_ERRORS = frozenset(
    {
        sqlite3.SQLITE_FULL,
        sqlite3.SQLITE_IOERR,
        sqlite3.SQLITE_CORRUPT,
        sqlite3.SQLITE_NOTADB,
        sqlite3.SQLITE_READONLY,
        sqlite3.SQLITE_CANTOPEN,
        sqlite3.SQLITE_BUSY,
    }
)


@dataclass(frozen=True)
class _Pending:
    command: Command[Any]
    after: Callable[[Any], None] | None
    future: Future[Any]


class Writer:
    def __init__(self, database: Database) -> None:
        self._database = database
        self._queue: SimpleQueue[_Pending | None] = SimpleQueue()
        self._condition = threading.Condition()
        self._committed = 0
        self._durable = 0
        self._waiting: list[tuple[int, Callable[[], None]]] = []
        self.is_stopping = False
        self._is_over = False
        self._threads = [
            threading.Thread(target=self._write, name="writer"),
            threading.Thread(target=self._copy_log, name="checkpoint"),
        ]
        for thread in self._threads:
            thread.start()

    def submit(
        self, command: Command[Result], after: Callable[[Result], None] | None = None
    ) -> Future[Result]:
        """Queue a command. `after` receives its result on the writer thread, once it is committed.

        The future fails with what the command raised, and then nothing of it is stored, or with `StorageError`.
        """
        if self.is_stopping:
            raise StorageError("the coordinator is stopping")
        future: Future[Result] = Future()
        self._queue.put(_Pending(command, after, future))
        return future

    def run(self, command: Command[Result], after: Callable[[Result], None] | None = None) -> Result:
        return self.submit(command, after).result()

    def run_durable(self, command: Command[Result], after: Callable[[Result], None] | None = None) -> Result:
        """Like `run`, and return only when a power cut can no longer undo it."""
        result = self.run(command, after)
        done = threading.Event()
        self.when_durable(done.set)
        if not done.wait(_DURABLE_WITHIN_S):
            raise StorageError("the disk did not confirm the change in time; ask again, repeating is safe")
        return result

    def when_durable(self, callback: Callable[[], None]) -> None:
        """Call back, on the checkpoint thread, when everything committed so far is on the disk."""
        with self._condition:
            self._waiting.append((self._committed, callback))
            self._condition.notify_all()

    def close(self) -> None:
        """Finish what is queued, then stop both threads."""
        self.is_stopping = True
        self._queue.put(None)
        self._threads[0].join()
        with self._condition:
            self._is_over = True
            self._condition.notify_all()
        self._threads[1].join()

    def _write(self) -> None:
        while (first := self._queue.get()) is not None:
            group = [first]
            is_last = False
            while len(group) < GROUP and not is_last:
                try:
                    item = self._queue.get_nowait()
                except Empty:
                    break
                is_last = item is None
                group += [item] if item else []
            self._commit(group)
            if is_last:
                return

    def _commit(self, group: list[_Pending]) -> None:
        connection = self._database.writer
        try:
            connection.execute("BEGIN IMMEDIATE")
            results = [_attempt(connection, item.command) for item in group]
            connection.execute("COMMIT")
        except sqlite3.Error as error:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            refusal = StorageError(f"the database cannot write: {error}; free disk space or check the disk")
            for item in group:
                item.future.set_exception(refusal)
            return
        with self._condition:
            self._committed += 1
        for item, (value, failure) in zip(group, results, strict=True):
            _settle(item, value, failure)

    def _copy_log(self) -> None:
        connection = connect(self._database.path)
        while True:
            with self._condition:
                self._condition.wait_for(lambda: self._is_over or self._waiting, timeout=CHECKPOINT_EVERY_S)
                target, is_over = self._committed, self._is_over
            if target > self._durable and _try_checkpoint(connection):
                self._durable = target
            self._call_back()
            if is_over:
                connection.close()
                return
            if self._waiting:
                # A reader in the middle of a block holds the log for a moment.
                time.sleep(_RETRY_S)

    def _call_back(self) -> None:
        with self._condition:
            ready = [callback for number, callback in self._waiting if number <= self._durable]
            self._waiting = [item for item in self._waiting if item[0] > self._durable]
        for callback in ready:
            callback()


def _attempt(connection: sqlite3.Connection, command: Command[Any]) -> tuple[Any, BaseException | None]:
    """Run one command inside the group; its failure undoes only itself."""
    connection.execute("SAVEPOINT command")
    try:
        value = command(connection)
    except Exception as error:
        if isinstance(error, sqlite3.Error) and _is_disk_error(error):
            raise
        connection.execute("ROLLBACK TO command")
        connection.execute("RELEASE command")
        return None, error
    connection.execute("RELEASE command")
    return value, None


def _try_checkpoint(connection: sqlite3.Connection) -> bool:
    try:
        return checkpoint(connection)
    except sqlite3.Error:
        # Nothing is reported as durable; whoever waits for it gets an error, and the next round tries again.
        return False


def _is_disk_error(error: sqlite3.Error) -> bool:
    return getattr(error, "sqlite_errorcode", 0) & 0xFF in _DISK_ERRORS


def _settle(item: _Pending, value: Any, failure: BaseException | None) -> None:
    if failure is None and item.after:
        try:
            item.after(value)
        except Exception as error:
            failure = error
    if failure is None:
        item.future.set_result(value)
    else:
        item.future.set_exception(failure)
