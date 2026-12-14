"""Where the guard keeps its state: one file per agent, plus the resumption counts of each task.

All writes are atomic. It decides nothing; it only stores and expires.
"""

from contextlib import AbstractContextManager, suppress
from pathlib import Path

from astronous.common.clock import Clock
from astronous.common.errors import StateError
from astronous.common.files import exclusive_lock, read_json, write_json, write_text
from astronous.safety.loop_guard.memory import AgentState
from astronous.safety.loop_guard.model import AgentId
from astronous.safety.loop_guard.signature import signature

SECONDS_PER_DAY = 86_400
CLEAN_INTERVAL_SECONDS = 3_600


class StateStore:
    def __init__(self, directory: Path, clock: Clock) -> None:
        self._agents = directory / "agents"
        self._cycles = directory / "cycles.json"
        self._lock = directory / "cycles.lock"
        self._agent_locks = directory / "locks"
        self._marker = directory / ".cleaned"
        self._clock = clock

    def _agent_file(self, agent: AgentId) -> Path:
        return self._agents / f"{signature(agent.key(), 16)}.json"

    def exclusive(self, agent: AgentId) -> AbstractContextManager[None]:
        """Hold the state of an agent from its load to its save: an agent may finish several calls at once.

        Agents share 256 lock files, so there is nothing to clean up after them.
        """
        return exclusive_lock(self._agent_locks / f"{signature(agent.key(), 2)}.lock")

    def load(self, agent: AgentId) -> AgentState:
        """Return the stored state, or an empty one for a new agent.

        Raises:
            StateError: The file is corrupt; the caller decides to start over.
        """
        stored = read_json(self._agent_file(agent))
        return AgentState() if stored is None else AgentState.from_dict(stored)

    def save(self, agent: AgentId, state: AgentState) -> None:
        write_json(self._agent_file(agent), state.to_dict())

    def _read_cycles(self) -> dict[str, dict[str, dict[str, float]]]:
        stored: dict[str, dict[str, dict[str, float]]] = read_json(self._cycles, {})
        try:
            for entries in stored.values():
                for entry in entries.values():
                    float(entry["count"]), float(entry["at"])
        except (AttributeError, KeyError, TypeError, ValueError) as error:
            raise StateError(
                f"{self._cycles} has an unexpected shape ({error!r}); remove it to start over"
            ) from error
        return stored

    def cycles(self, task: str, validity_hours: float) -> dict[str, int]:
        """Return, per error signature, how many resumptions of `task` ended on it within the validity.

        Raises:
            StateError: The stored counts are corrupt.
        """
        entries = self._read_cycles().get(task, {})
        oldest = self._clock() - validity_hours * 3600
        return {error: int(entry["count"]) for error, entry in entries.items() if entry["at"] >= oldest}

    def count_cycle(self, task: str, error: str, validity_hours: float) -> None:
        """Add one resumption of `task` that ended on `error`; an expired count starts again from one.

        Expired counts of every task are dropped: the file is read at each check, so it must not grow with history.
        """
        now = self._clock()
        oldest = now - validity_hours * 3600
        with exclusive_lock(self._lock):
            valid = {
                name: {key: entry for key, entry in entries.items() if entry["at"] >= oldest}
                for name, entries in self._read_cycles().items()
            }
            entries = valid.setdefault(task, {})
            previous = entries[error]["count"] if error in entries else 0
            entries[error] = {"count": previous + 1, "at": now}
            write_json(self._cycles, {name: entries for name, entries in valid.items() if entries})

    def forget_task(self, task: str) -> None:
        """Drop the resumption counts of a task whose error was overcome."""
        with exclusive_lock(self._lock):
            everything = self._read_cycles()
            if everything.pop(task, None) is not None:
                write_json(self._cycles, everything)

    def idle_files(self, days: float) -> list[Path]:
        """List the agent files not touched for `days`. Only files this store wrote are considered."""
        oldest = self._clock() - days * SECONDS_PER_DAY
        idle = []
        for path in sorted(self._agents.glob("*.json")):
            # Another process may be cleaning too.
            with suppress(FileNotFoundError):
                if path.stat().st_mtime < oldest:
                    idle.append(path)
        return idle

    def remove(self, paths: list[Path]) -> int:
        for path in paths:
            path.unlink(missing_ok=True)
        return len(paths)

    def clean_when_due(self, days: float) -> int:
        """Remove idle agent files, at most once an hour. Returns how many were removed."""
        now = self._clock()
        if abs(now - self._last_cleaning()) < CLEAN_INTERVAL_SECONDS:
            return 0
        removed = self.remove(self.idle_files(days))
        write_text(self._marker, str(now))
        return removed

    def _last_cleaning(self) -> float:
        try:
            return float(self._marker.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return 0.0
