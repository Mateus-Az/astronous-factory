"""The values cleanup passes around: what could be cleaned, why it is safe or not, and what happened. Holds no rule."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


def printable(text: str) -> str:
    """Escape the bytes of a path or command that are not UTF-8, so that a report of it can be written."""
    return text.encode("utf-8", "backslashreplace").decode("utf-8")


class Kind(StrEnum):
    PROCESS = "process"
    WORKTREE = "worktree"
    CAPTURE = "capture"


class Verdict(StrEnum):
    SAFE = "safe"
    PROTECTED = "protected"
    UNCERTAIN = "uncertain"


@dataclass(frozen=True)
class ProcessTarget:
    machine: str
    pid: int
    pgid: int
    started_at: float
    command: str
    folder: str
    alone: bool
    """Signal only the pid: its group holds an agent or a connection that must survive."""


@dataclass(frozen=True)
class CaptureFile:
    path: str
    size: int
    expired: bool
    """Past the retention; the others go only while the disk is below its goal."""


@dataclass
class Findings:
    """What a check learned: every proof that held, every blocker that forbids, every doubt for lack of data."""

    proofs: list[str] = field(default_factory=list)
    blockers: list[str] = field(default_factory=list)
    doubts: list[str] = field(default_factory=list)

    def require(self, holds: bool, proof: str, blocker: str) -> bool:
        (self.proofs if holds else self.blockers).append(proof if holds else blocker)
        return holds

    @property
    def verdict(self) -> Verdict:
        if self.blockers:
            return Verdict.PROTECTED
        return Verdict.UNCERTAIN if self.doubts else Verdict.SAFE


@dataclass(frozen=True)
class Candidate:
    id: str
    kind: Kind
    target: str
    owner: str
    findings: Findings
    size_bytes: int = 0
    process: ProcessTarget | None = None
    files: tuple[CaptureFile, ...] = ()

    @property
    def verdict(self) -> Verdict:
        return self.findings.verdict

    def to_dict(self) -> dict[str, Any]:
        found = self.findings
        data: dict[str, Any] = {
            "id": self.id,
            "kind": self.kind.value,
            "target": printable(self.target),
            "owner": printable(self.owner),
            "verdict": self.verdict.value,
            "proofs": [printable(text) for text in found.proofs],
            "blockers": [printable(text) for text in found.blockers],
            "doubts": [printable(text) for text in found.doubts],
            "size_bytes": self.size_bytes,
        }
        if self.process:
            data["process"] = {
                "machine": self.process.machine,
                "pid": self.process.pid,
                "command": printable(self.process.command),
            }
        if self.files:
            data["file_count"] = len(self.files)
        return data


@dataclass(frozen=True)
class Entry:
    """A candidate and the way to look at it again just before acting. `reassess` returns None when it is gone."""

    candidate: Candidate
    reassess: Callable[[], Candidate | None]


@dataclass(frozen=True)
class Audit:
    generated_at: float
    free_gb: float
    facts_age_minutes: float | None
    facts_stale: bool
    prunable_worktrees: int
    entries: tuple[Entry, ...]
    problems: tuple[str, ...] = ()
    """Machines that could not be listed: what runs there is unknown, not absent."""

    def count(self, verdict: Verdict) -> int:
        return sum(1 for entry in self.entries if entry.candidate.verdict is verdict)

    @property
    def reclaimable_bytes(self) -> int:
        return sum(e.candidate.size_bytes for e in self.entries if e.candidate.verdict is Verdict.SAFE)

    def to_dict(self) -> dict[str, Any]:
        return {
            "generated_at": int(self.generated_at),
            "free_gb": self.free_gb,
            "facts_age_minutes": self.facts_age_minutes,
            "facts_stale": self.facts_stale,
            "summary": {
                "safe": self.count(Verdict.SAFE),
                "protected": self.count(Verdict.PROTECTED),
                "uncertain": self.count(Verdict.UNCERTAIN),
                "reclaimable_bytes": self.reclaimable_bytes,
                "prunable_worktrees": self.prunable_worktrees,
            },
            "problems": list(self.problems),
            "items": [entry.candidate.to_dict() for entry in self.entries],
        }


@dataclass
class Execution:
    executed_at: float
    removed: list[Mapping[str, Any]] = field(default_factory=list)
    kept: list[Mapping[str, str]] = field(default_factory=list)
    failed: list[Mapping[str, str]] = field(default_factory=list)
    freed_bytes: int = 0
    free_gb_after: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "executed_at": int(self.executed_at),
            "removed": self.removed,
            "kept": [{key: printable(text) for key, text in item.items()} for item in self.kept],
            "failed": self.failed,
            "freed_bytes": self.freed_bytes,
            "free_gb_after": self.free_gb_after,
        }
