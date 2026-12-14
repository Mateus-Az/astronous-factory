"""Opens the database file safely and hands out connections. Holds no business rule.

A damaged file is never replaced by an empty one: the state of every request would silently be gone.
"""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from queue import Empty, LifoQueue

from astronous.common.errors import StateError
from astronous.coordinator.schema import ADDITIONS, SCRIPT, VERSION

_IDLE_READERS = 16
LOG_PAGES = 16_384
"""Pages of 4 KiB in the log, 64 MB, after which it is started again."""
_BUSY_S = 10
_RESTART_WITHIN_MS = 200


class Database:
    """One write connection, owned by the writer thread, and read connections for everybody else."""

    def __init__(self, path: Path, boot: str) -> None:
        """Open or create the file and mark it as in use.

        Raises:
            StateError: The file is damaged, empty, or written by another version.
        """
        self.path = path
        self.boot = boot
        self._readers: LifoQueue[sqlite3.Connection] = LifoQueue(_IDLE_READERS)
        is_new = _is_new(path)
        self.writer = sqlite3.connect(path, isolation_level=None, check_same_thread=False, timeout=_BUSY_S)
        try:
            configure(self.writer)
            self.was_clean = is_new or _check(self.writer, path)
            if is_new:
                _create(self.writer)
            self.writer.executescript(ADDITIONS)
            self.writer.execute("INSERT OR REPLACE INTO meta VALUES ('boot', ?)", (boot,))
            self.writer.execute("INSERT OR REPLACE INTO meta VALUES ('clean_shutdown', '0')")
            checkpoint(self.writer)
        except sqlite3.DatabaseError as error:
            self.writer.close()
            raise StateError(_damaged(path, str(error))) from error
        except StateError:
            self.writer.close()
            raise

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        """Lend a connection that sees one moment of the data for the whole block."""
        try:
            connection = self._readers.get_nowait()
        except Empty:
            connection = connect(self.path)
            connection.execute("PRAGMA query_only = 1")
        connection.execute("BEGIN")
        try:
            yield connection
        finally:
            connection.execute("ROLLBACK")
            if self._readers.full():
                connection.close()
            else:
                self._readers.put(connection)

    def close(self) -> None:
        """Record a clean end. Call it after the writer thread stopped."""
        while not self._readers.empty():
            self._readers.get_nowait().close()
        self.writer.execute("INSERT OR REPLACE INTO meta VALUES ('clean_shutdown', '1')")
        checkpoint(self.writer)
        self.writer.close()


def connect(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(path, isolation_level=None, check_same_thread=False, timeout=_BUSY_S)
    configure(connection)
    return connection


def configure(connection: sqlite3.Connection) -> None:
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA journal_mode = WAL")
    # A power cut may lose the last commits, never the file; what cannot be lost waits for a checkpoint.
    connection.execute("PRAGMA synchronous = NORMAL")
    # Another thread does it: inside a commit, a checkpoint made every heartbeat wait for the disk.
    connection.execute("PRAGMA wal_autocheckpoint = 0")


def checkpoint(connection: sqlite3.Connection) -> bool:
    """Copy the log into the database; True when everything committed before the call is on the disk.

    A log that became long is started again. SQLite does that by itself only when nobody reads for a moment, and with
    a thousand agents there is no such moment: the log grew by 7 MB per second.
    """
    busy, in_log, copied = connection.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
    if in_log > LOG_PAGES:
        # Changes wait while the readers of this moment finish, so a slow reader ends the attempt, not the work.
        connection.execute(f"PRAGMA busy_timeout = {_RESTART_WITHIN_MS}")
        busy, in_log, copied = connection.execute("PRAGMA wal_checkpoint(RESTART)").fetchone()
        connection.execute(f"PRAGMA busy_timeout = {_BUSY_S * 1000}")
    return not busy and in_log == copied


def _is_new(path: Path) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if path.stat().st_size == 0:
            raise StateError(_damaged(path, "the file is empty"))
        return False
    log = path.with_name(f"{path.name}-wal")
    if log.exists():
        raise StateError(_damaged(path, f"it is missing, but {log.name} is there"))
    return True


def _create(connection: sqlite3.Connection) -> None:
    version = f"INSERT INTO meta VALUES ('schema_version', '{VERSION}');"
    connection.executescript(f"BEGIN; {SCRIPT} {version} COMMIT;")


def _check(connection: sqlite3.Connection, path: Path) -> bool:
    """Return whether the last run ended cleanly; after one that did not, look for damage."""
    found = dict(connection.execute("SELECT key, value FROM meta").fetchall())
    if found.get("schema_version") != VERSION:
        version = found.get("schema_version", "unknown")
        raise StateError(
            f"{path} has version {version}; this release reads {VERSION}. Use the release that wrote it"
        )
    if found.get("clean_shutdown") == "1":
        return True
    verdict = connection.execute("PRAGMA quick_check").fetchone()[0]
    if verdict != "ok":
        raise StateError(_damaged(path, verdict))
    return False


def _damaged(path: Path, detail: str) -> str:
    return (
        f"{path} is damaged ({detail}); restore it from a backup, or move it away to start without any state"
    )
