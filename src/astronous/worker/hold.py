"""Asks the owner of this machine, with a declared program, what to leave alone for now. It stops nothing that runs."""

import os
import signal
import subprocess
import threading
from collections.abc import Mapping

from astronous.config.model import HOLD_ALL

Commands = Mapping[str, tuple[str, ...]]
"""Resource, or `all`, to the program that answers for it."""
TIMEOUT_S = 5.0


class Holds:
    """The last answers. What was not answered yet counts as kept, so nothing starts before the owner was asked."""

    def __init__(self, timeout_s: float = TIMEOUT_S) -> None:
        self._timeout_s = timeout_s
        self._lock = threading.Lock()
        self._commands: Commands = {}
        self.answers: Mapping[str, str] = {}
        """Why each one is kept; empty for what is free."""
        self.changed = threading.Event()
        """Set when there is something else to ask."""

    def use(self, commands: Commands) -> None:
        with self._lock:
            if commands != self._commands:
                self._commands, self.answers = commands, {}
                self.changed.set()

    def look(self) -> bool:
        """Ask everything once; tell whether an answer changed."""
        commands = self._commands
        answers = {name: _ask(command, self._timeout_s) for name, command in commands.items()}
        with self._lock:
            if commands is not self._commands or answers == self.answers:
                return False
            self.answers = answers
            return True

    def limit(self, free: Mapping[str, float]) -> dict[str, float]:
        """Take what is kept out of what this machine offers."""
        with self._lock:
            kept = {name for name in self._commands if self.answers.get(name, "not asked")}
        if HOLD_ALL in kept:
            return {}
        return {name: 0.0 if name in kept else amount for name, amount in free.items()}


def _ask(command: tuple[str, ...], timeout_s: float) -> str:
    """Return why the owner keeps it, empty when not. Without a clear answer it is kept."""
    quiet = subprocess.DEVNULL
    try:
        process = subprocess.Popen(command, stdin=quiet, stdout=quiet, stderr=quiet, start_new_session=True)
    except OSError as error:
        return f"{command[0]} cannot start: {error.strerror}"
    try:
        return "" if process.wait(timeout_s) else "its owner uses it"
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait()
        return f"{command[0]} did not answer within {timeout_s:g} s"
