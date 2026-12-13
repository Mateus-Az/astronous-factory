"""What every check needs to judge one event, and the path helpers they share. Pure apart from the injected resolver."""

from __future__ import annotations

import fnmatch
import posixpath
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace

from astronous.safety.guard.model import Scope, Violation
from astronous.safety.guard.policy import Policy
from astronous.safety.guard.shell import UNKNOWN

Resolver = Callable[[str], str]
"""Maps a path to its real location, following symbolic links (`os.path.realpath` in production)."""


@dataclass(frozen=True)
class Context:
    policy: Policy
    scope: Scope
    current_branch: str
    environment: Mapping[str, str]
    roots: frozenset[str]
    """Folders the task may change: worktree, delivery and temporary folders. Empty means no limit declared."""
    homes: frozenset[str]
    resolve_real: Resolver

    def violation(self, rule: str, target: str, reason: str) -> Violation:
        return Violation(rule, target, reason, self.policy.alternatives[rule])


@dataclass
class Walk:
    """Where the command line has got to: the working directory and whether it runs on another host."""

    cwd: str | None
    remote: bool
    violations: list[Violation]
    """Shared by every fork of the walk, so a violation inside a substitution is not lost."""

    def fork(self, *, cwd: str | None, remote: bool) -> Walk:
        return replace(self, cwd=cwd, remote=remote)


def build_roots(scope: Scope, home: str, resolve_real: Resolver) -> frozenset[str]:
    roots: set[str] = set()
    for entry in (scope.worktree, scope.delivery, *scope.temporary):
        if not entry:
            continue
        expanded = home + entry[1:] if entry.startswith("~") and home else entry
        roots |= {posixpath.normpath(expanded), resolve_real(expanded)}
    return frozenset(roots)


def build_homes(environment: Mapping[str, str], resolve_real: Resolver) -> frozenset[str]:
    home = environment.get("HOME", "")
    return frozenset({posixpath.normpath(home), resolve_real(home)}) if home else frozenset()


def candidates(path: str, cwd: str | None, resolve_real: Resolver) -> list[str]:
    """Return `[written form, real parent + name, fully real]` for `path`, or `[]` when it cannot be known.

    Checking the real parent catches a link inside the worktree that points outside it, even when the final name
    does not exist yet.
    """
    if UNKNOWN in path or (cwd is None and not posixpath.isabs(path)):
        return []
    target = posixpath.normpath(posixpath.join(cwd or "/", path))
    parent = posixpath.join(resolve_real(posixpath.dirname(target)), posixpath.basename(target))
    return [target, parent, resolve_real(target)]


def is_inside(path: str, roots: frozenset[str], *, root_itself_counts: bool) -> bool:
    """Tell whether `path` is under one of `roots` (a root may be a glob such as `/tmp/*job*`)."""
    return any(
        fnmatch.fnmatchcase(path, f"{root}/*") or (root_itself_counts and fnmatch.fnmatchcase(path, root))
        for root in roots
    )
