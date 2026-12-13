"""What every check needs to judge one event, and the path helpers they share. Pure apart from the injected resolver."""

from __future__ import annotations

import fnmatch
import posixpath
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from functools import lru_cache

from astronous.safety.guard.model import Scope, Violation
from astronous.safety.guard.policy import Policy
from astronous.safety.guard.shell import UNKNOWN

_GLOB = re.compile(r"[*?\[]")

Resolver = Callable[[str], str]
"""Maps a path to its real location, following symbolic links (`os.path.realpath` in production)."""


def matches(text: str, patterns: tuple[str, ...]) -> bool:
    """Tell whether one of the glob patterns fits the whole text."""
    return _union(patterns).fullmatch(text) is not None


@lru_cache(maxsize=64)
def _union(patterns: tuple[str, ...]) -> re.Pattern[str]:
    """Join the patterns in one expression: a long command line is tested word by word against all of them."""
    return re.compile("|".join(map(fnmatch.translate, patterns)) or r"(?!)")


@dataclass(frozen=True)
class Context:
    policy: Policy
    scope: Scope
    current_branch: str
    roots: frozenset[str]
    """Folders the task may change: worktree, delivery and temporary folders. Empty means no limit declared."""
    homes: frozenset[str]
    resolve_real: Resolver

    def violation(self, rule: str, target: str, reason: str) -> Violation:
        return Violation(rule, target, reason, self.policy.alternatives[rule])


@dataclass
class Budget:
    """Characters that nested command lines may still take, so that text that builds text cannot run forever."""

    characters: int

    def spend(self, characters: int) -> bool:
        self.characters -= characters
        return self.characters >= 0


@dataclass
class Walk:
    """Where the command line has got to: folder, variables, nesting, and whether it runs on another host."""

    cwd: str | None
    environment: dict[str, str]
    violations: list[Violation]
    """Shared by every fork of the walk, so a violation inside a substitution is not lost."""

    budget: Budget
    """Shared by every fork of the walk."""

    remote: bool = False
    depth: int = 0
    input_text: str | None = None
    """What a shell started here reads from standard input, when the line itself gives it."""

    def fork(self) -> Walk:
        """Return a walk for a child shell: what it changes does not come back."""
        return replace(self, environment=dict(self.environment), depth=self.depth + 1)

    def change_directory(self, cwd: str | None) -> None:
        self.cwd = cwd
        self.environment["PWD"] = cwd or UNKNOWN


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
    written = posixpath.join(cwd or "/", path)
    real = resolve_real(written)
    folder, name = posixpath.split(written)
    # `link/..` is the parent of where the link leads, not the folder that holds the link: let the resolver walk it.
    parent = real if name in ("", ".", "..") else posixpath.join(resolve_real(folder), name)
    return [posixpath.normpath(written), posixpath.normpath(parent), posixpath.normpath(real)]


def lies_outside(path: str, cwd: str | None, context: Context) -> bool:
    """Tell whether a path with an unknown part is surely outside the scope: its known folder holds no root."""
    known, _, rest = path.partition(UNKNOWN)
    if not known or ".." in rest or not context.roots or (cwd is None and not posixpath.isabs(known)):
        return False
    folder = posixpath.join(cwd or "/", posixpath.dirname(known))
    return all(
        not is_inside(form, context.roots, root_itself_counts=True)
        and not _may_hold_a_root(form, context.roots)
        for form in (posixpath.normpath(folder), posixpath.normpath(context.resolve_real(folder)))
    )


def _may_hold_a_root(folder: str, roots: frozenset[str]) -> bool:
    for root in roots:
        literal = _GLOB.split(root, maxsplit=1)[0]
        if f"{root}/".startswith(f"{folder.rstrip('/')}/") or (
            literal != root and folder.startswith(literal)
        ):
            return True
    return False


def change_directory(cwd: str | None, target: str) -> str | None:
    """Return the folder after `cd target`, or `None` when it cannot be known."""
    if UNKNOWN in target or (cwd is None and not posixpath.isabs(target)):
        return None
    return posixpath.normpath(posixpath.join(cwd or "/", target))


def is_inside(path: str, roots: frozenset[str], *, root_itself_counts: bool) -> bool:
    """Tell whether `path` is under one of `roots` (a root may be a glob such as `/tmp/*job*`)."""
    return any(
        path.startswith(f"{root}/")
        or fnmatch.fnmatchcase(path, f"{root}/*")
        or (root_itself_counts and (path == root or fnmatch.fnmatchcase(path, root)))
        for root in roots
    )
