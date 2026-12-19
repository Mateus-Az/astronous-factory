"""Values that cross the boundaries of onboarding. All immutable."""

from collections.abc import Mapping
from dataclasses import dataclass, field

KINDS = ("configure", "build", "lint", "test")


@dataclass(frozen=True)
class Manager:
    name: str
    file: str | None = None
    dir_args: tuple[str, ...] = ()
    reason: str = ""


@dataclass(frozen=True)
class Candidate:
    argv: tuple[str, ...]
    reason: str
    confidence: float
    file: str | None = None
    contains: str | None = None
    script: str | None = None
    manager: str | None = None
    platforms: tuple[str, ...] = ()


@dataclass(frozen=True)
class Aggregate:
    file: str
    contains: str


@dataclass(frozen=True)
class GateHints:
    cpu: int = 2
    memory_gb: int = 2
    timeout_minutes: int = 20


@dataclass(frozen=True)
class Stack:
    name: str
    label: str
    markers: tuple[str, ...]
    extensions: tuple[str, ...] = ()
    managers: tuple[Manager, ...] = ()
    default_manager: str | None = None
    default_dir_args: tuple[str, ...] = ()
    aggregates: tuple[Aggregate, ...] = ()
    prepare_for_test: tuple[str, ...] = ()
    fallback: bool = False
    gate: GateHints = field(default_factory=GateHints)
    note: str | None = None
    commands: Mapping[str, tuple[Candidate, ...]] = field(default_factory=dict)


@dataclass(frozen=True)
class Rule:
    name: str
    reason: str
    paths: tuple[str, ...]


@dataclass(frozen=True)
class Signals:
    ignore_dirs: frozenset[str]
    small_files: int
    medium_files: int
    risks: tuple[Rule, ...]
    ci: Mapping[str, tuple[str, ...]]
    agent_instructions: tuple[str, ...]


@dataclass(frozen=True)
class Catalog:
    stacks: tuple[Stack, ...]
    signals: Signals
    agent_programs: tuple[str, ...]

    def readable_patterns(self) -> tuple[str, ...]:
        """Patterns of the files whose text detection may need, found in any folder."""
        patterns: set[str] = set()
        for stack in self.stacks:
            patterns.update(aggregate.file for aggregate in stack.aggregates)
            for candidate in (c for candidates in stack.commands.values() for c in candidates):
                if candidate.file and (candidate.script or candidate.contains):
                    patterns.add(candidate.file)
        return tuple(sorted(patterns))


@dataclass(frozen=True)
class ProjectFacts:
    """What reading a folder revealed. Nothing in it was executed."""

    root_name: str
    files: frozenset[str]
    texts: Mapping[str, str]
    extension_counts: Mapping[str, int]
    total_bytes: int
    truncated: bool
    repository: str | None
    branch: str | None


@dataclass(frozen=True)
class Command:
    kind: str
    argv: tuple[str, ...]
    reason: str
    confidence: float


@dataclass(frozen=True)
class Component:
    stack: str
    label: str
    directory: str
    manager: str | None
    commands: tuple[Command, ...]
    missing: tuple[str, ...]
    prepare_for_test: tuple[str, ...]
    gate: GateHints
    note: str | None


@dataclass(frozen=True)
class Signal:
    kind: str
    name: str
    paths: tuple[str, ...]
    reason: str


@dataclass(frozen=True)
class Size:
    files: int
    bytes: int
    label: str
    truncated: bool


@dataclass(frozen=True)
class Findings:
    name: str
    components: tuple[Component, ...]
    languages: tuple[tuple[str, int], ...]
    signals: tuple[Signal, ...]
    size: Size
    repository: str | None
    branch: str | None
