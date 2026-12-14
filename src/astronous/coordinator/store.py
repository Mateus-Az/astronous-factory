"""Applies one change at a time and tells the memory of the factory what it meant, once it is committed."""

import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import TypeVar

from astronous.common.clock import Clock
from astronous.coordinator.database import Database
from astronous.coordinator.writer import Writer

Value = TypeVar("Value")


@dataclass
class Change:
    """One command while it runs: the write connection, the time, and what memory must learn afterwards."""

    connection: sqlite3.Connection
    now: float
    taken: dict[str, Mapping[str, int]] = field(default_factory=dict)
    """Job or request to what it uses from now on."""
    released: list[str] = field(default_factory=list)
    """Jobs and requests that ended, or never started, and gave back what they used."""
    facts: set[str] = field(default_factory=set)
    """Keys of the facts that changed; whoever waits for them is looked at again."""
    due: set[str] = field(default_factory=set)
    """Subjects to look at again whatever they wait for."""
    machines: set[str] = field(default_factory=set)
    """Machines with something new to claim."""
    has_held_jobs: bool = False
    """A job waits until this change is on the disk."""


Listener = Callable[[Change], None]


class Store:
    def __init__(self, database: Database, clock: Clock) -> None:
        self.database = database
        self.clock = clock
        self._writer = Writer(database)
        self._listeners: list[Listener] = []

    def listen(self, listener: Listener) -> None:
        """Call `listener` on the writer thread after each committed change. It must not block."""
        self._listeners.append(listener)

    def change(self, operation: Callable[[Change], Value]) -> Value:
        """Run an operation in its own transaction and return when it is committed.

        Raises:
            StorageError: The database cannot write. Nothing of the operation is stored.
        """
        return self._writer.run(self._command(operation), self._tell)[0]

    def change_durably(self, operation: Callable[[Change], Value]) -> Value:
        """Like `change`, for what a person or another system will rely on even after a power cut."""
        return self._writer.run_durable(self._command(operation), self._tell)[0]

    def when_durable(self, operation: Callable[[Change], None]) -> None:
        """Run an operation once everything committed so far is on the disk, without waiting for it."""
        self._writer.when_durable(lambda: self._submit(operation))

    def close(self) -> None:
        self._writer.close()
        self.database.close()

    def _submit(self, operation: Callable[[Change], None]) -> None:
        if not self._writer.is_stopping:
            self._writer.submit(self._command(operation), self._tell)

    def _command(
        self, operation: Callable[[Change], Value]
    ) -> Callable[[sqlite3.Connection], tuple[Value, Change]]:
        def command(connection: sqlite3.Connection) -> tuple[Value, Change]:
            change = Change(connection, self.clock())
            return operation(change), change

        return command

    def _tell(self, outcome: tuple[Value, Change]) -> None:
        for listener in self._listeners:
            listener(outcome[1])
