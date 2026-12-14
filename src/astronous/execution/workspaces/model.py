"""The values of the pool and its errors. Holds no rule and touches no file."""

import os
import secrets
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from astronous.common.clock import Clock, system_clock
from astronous.common.errors import AstronousError


class WorkspaceError(AstronousError):
    """A workspace could not be prepared, handed out or taken back."""


class GitError(WorkspaceError):
    """Git failed. The message has the end of what it said."""


class PrepareError(WorkspaceError):
    """A prepare command failed, took too long or changed files of the project."""


class LeaseError(WorkspaceError):
    """The holder has no such lease, or already has another one."""


class NoRoomError(WorkspaceError):
    """The limits are reached and everything left is in use or has unpublished work."""


class CacheAccess(StrEnum):
    """What an agent receives for a cache; only trusted prepare commands write to the shared one."""

    READ_ONLY = "read_only"
    PRIVATE = "private"


class State(StrEnum):
    BUILDING = "building"
    """Being filled by a live process. Without one it is a leftover: no agent has seen it."""
    READY = "ready"
    LEASED = "leased"
    RETURNING = "returning"
    """Being checked for unpublished work. Without a live process the check starts again."""
    KEPT = "kept"
    """Over, but it has work that exists nowhere else. Only a person removes it."""


class Start(StrEnum):
    READY = "ready"
    COPIED = "copied"
    """No copy was ready, so the prepared template was copied while the agent waited."""
    ALONE = "alone"
    """No template fits this commit, so it was prepared inside its own copy."""


@dataclass(frozen=True)
class Project:
    name: str
    repository: Path
    """A local Git repository that has the commits. Its objects are borrowed, never written."""
    base: str = "origin/main"
    prepare: tuple[tuple[str, ...], ...] = ()
    key_files: tuple[str, ...] = ()
    versions: tuple[tuple[str, ...], ...] = ()
    ready: int = 2
    timeout_s: float = 1200
    environment: Mapping[str, str] = field(default_factory=dict)
    inherit: tuple[str, ...] = ()
    caches: Mapping[str, CacheAccess] = field(default_factory=dict)


@dataclass(frozen=True)
class Limits:
    copies: int
    disk: int
    keep_free: int
    cache: int


@dataclass(frozen=True)
class Settings:
    limits: Limits
    lease_s: float
    retry_after_s: float
    projects: Mapping[str, Project]


@dataclass(frozen=True)
class Command:
    """One program to run inside a copy."""

    arguments: tuple[str, ...]
    folder: Path
    environment: Mapping[str, str]
    timeout_s: float
    trusted: bool
    """False when the commit may come from an agent: a sandbox should hold it."""


@dataclass(frozen=True)
class Ended:
    exit_code: int
    output: str
    """The end of what it printed."""


Runner = Callable[[Command], Ended]
"""Runs a command to its end. Raises `PrepareError` when it cannot start or takes too long."""


@dataclass(frozen=True)
class Ports:
    """What the pool needs from outside, so tests and sandboxes can replace it."""

    run: Runner
    clock: Clock = system_clock
    timer: Callable[[], float] = time.monotonic
    new_id: Callable[[], str] = lambda: secrets.token_hex(8)
    # LIMIT: Windows has no call that flushes everything without administrator rights, so nothing is flushed
    # there; flush the files of a copy one by one when working copies are used on Windows.
    flush: Callable[[], None] = getattr(os, "sync", lambda: None)
    """Puts files on disk before a record says they are complete, so a power cut cannot leave them empty."""


@dataclass(frozen=True)
class Copy:
    """The record of one isolated copy, as stored on disk."""

    id: str
    project: str
    state: State
    repository: str = ""
    """Where its work must be found before the copy may go."""
    key: str = ""
    commit: str = ""
    holder: str = ""
    start: str = ""
    problem: str = ""
    reason: str = ""
    bytes: int = 0
    used_at: float = 0
    expires_at: float = 0
    tree: str = "tree"
    """Name of its working folder, unique among the copies; one made before that was so has this name."""


@dataclass(frozen=True)
class Template:
    """The record of one prepared tree. It never changes after it is built, and no agent receives it."""

    key: str
    project: str
    commit: str
    seconds: float
    """Plain checkout plus prepare commands: what each agent would wait without the pool."""
    bytes: int
    shares: bool
    """The file system shares the content of copies until one of them changes."""
    fixed_paths: int
    """Binary files that name the folder they were prepared in and cannot be corrected."""
    used_at: float
    current_at: float
    """When it last was the template of the project's base."""


@dataclass(frozen=True)
class Request:
    project: Project
    commit: str
    holder: str
    """Who uses it, such as a job key. Asking again with the same name returns the same copy."""


@dataclass(frozen=True)
class Workspace:
    """What an agent receives."""

    id: str
    path: Path
    start: Start
    seconds: float
    environment: Mapping[str, str]
    read_only: tuple[Path, ...]
    """Shared folders a sandbox must mount without write access."""
    problem: str = ""
    """Why the copy is not prepared; the agent can still work in it, perhaps to fix this."""


@dataclass(frozen=True)
class Returned:
    id: str
    kept: str = ""
    """Why the copy stays on disk; empty when it was removed."""


@dataclass(frozen=True)
class Warmed:
    project: str
    built: bool = False
    ready: int = 0
    missing: int = 0
    """Copies that did not fit in the limits."""
    busy: bool = False
    """Another process is doing it now."""


@dataclass(frozen=True)
class Recovered:
    removed: tuple[str, ...]
    kept: tuple[str, ...]
