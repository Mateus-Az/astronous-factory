"""What the guard remembers about one agent besides its recent steps."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from astronous.common.errors import StateError
from astronous.safety.loop_guard.model import Step


@dataclass(frozen=True)
class ChangeMark:
    """The worktree fingerprint last seen, and when (step count and time) it was first seen."""

    signature: str
    step_index: int
    at: float


@dataclass(frozen=True)
class Memory:
    total_steps: int = 0
    change: ChangeMark | None = None
    worktree_seen: bool = False
    last_verdict: tuple[str, str] | None = None
    interrupted_at: int | None = None
    counted_errors: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        change = self.change
        return {
            "total_steps": self.total_steps,
            "change": None if change is None else [change.signature, change.step_index, change.at],
            "worktree_seen": self.worktree_seen,
            "last_verdict": self.last_verdict,
            "interrupted_at": self.interrupted_at,
            "counted_errors": list(self.counted_errors),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Memory":
        change, last = data["change"], data["last_verdict"]
        return cls(
            total_steps=int(data["total_steps"]),
            change=None if change is None else ChangeMark(str(change[0]), int(change[1]), float(change[2])),
            worktree_seen=bool(data["worktree_seen"]),
            last_verdict=None if last is None else (str(last[0]), str(last[1])),
            interrupted_at=data["interrupted_at"],
            counted_errors=tuple(str(item) for item in data["counted_errors"]),
        )


@dataclass(frozen=True)
class AgentState:
    steps: tuple[Step, ...] = ()
    memory: Memory = Memory()

    def to_dict(self) -> dict[str, Any]:
        return {"steps": [vars(step) for step in self.steps], "memory": self.memory.to_dict()}

    @classmethod
    def from_dict(cls, data: object) -> "AgentState":
        """Rebuild a stored state.

        Raises:
            StateError: The stored value does not have the expected shape.
        """
        try:
            if not isinstance(data, Mapping):
                raise TypeError("not an object")
            return cls(
                steps=tuple(Step(**item) for item in data["steps"]),
                memory=Memory.from_dict(data["memory"]),
            )
        except (KeyError, TypeError, ValueError, IndexError) as error:
            raise StateError(
                f"agent state has an unexpected shape ({error!r}); it will be started over"
            ) from error
