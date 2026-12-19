"""What every check needs to judge one event, and the path helpers they share. Pure apart from the injected resolver."""

from __future__ import annotations

import fnmatch
import posixpath
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from functools import lru_cache

from astronous.safety.guard import winpaths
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
    dialect: str = "auto"
    """Command dialect being scanned: `auto` (POSIX), `powershell` or `cmd`."""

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
        roots |= {winpaths.normalize(expanded), winpaths.normalize(resolve_real(expanded))}
    return frozenset(roots)


def build_homes(environment: Mapping[str, str], resolve_real: Resolver) -> frozenset[str]:
    homes: set[str] = set()
    for candidate in (
        environment.get("HOME", ""),
        environment.get("USERPROFILE", ""),
        (environment.get("HOMEDRIVE", "") + environment.get("HOMEPATH", ""))
        if environment.get("HOMEDRIVE") and environment.get("HOMEPATH")
        else "",
    ):
        if candidate:
            homes |= {winpaths.normalize(candidate), winpaths.normalize(resolve_real(candidate))}
    return frozenset(homes)


def candidates(path: str, cwd: str | None, resolve_real: Resolver) -> list[str]:
    """Return `[written form, real parent + name, fully real]` for `path`, or `[]` when it cannot be known.

    Checking the real parent catches a link inside the worktree that points outside it, even when the final name
    does not exist yet.
    """
    if UNKNOWN in path or (cwd is None and not winpaths.is_abs(path)):
        return []
    written = winpaths.join(cwd or "/", path)
    real = _resolve_real_path(written, resolve_real)
    folder, name = posixpath.split(written)
    # `link/..` is the parent of where the link leads, not the folder that holds the link: let the resolver walk it.
    parent = (
        real if name in ("", ".", "..") else winpaths.join(_resolve_real_path(folder, resolve_real), name)
    )
    return [winpaths.normalize(written), winpaths.normalize(parent), real]


def _resolve_real_path(path: str, resolve_real: Resolver) -> str:
    """Resolve links before collapsing `..` so Windows `realpath` does not cancel `link/..` lexically."""
    slashed = winpaths.to_slashes(path)
    if ".." not in slashed.split("/"):
        return winpaths.normalize(resolve_real(path))
    current, rest = _split_root(slashed)
    for part in rest:
        if not part or part == ".":
            continue
        if part == "..":
            resolved = winpaths.normalize(resolve_real(current))
            current = winpaths.normalize(winpaths.join(resolved, ".."))
        else:
            current = winpaths.join(current, part)
    return winpaths.normalize(resolve_real(current))


def _split_root(slashed: str) -> tuple[str, list[str]]:
    if winpaths.is_drive_path(slashed):
        return f"{slashed[:2]}/", slashed[2:].lstrip("/").split("/")
    if slashed.startswith("//"):
        parts = slashed.lstrip("/").split("/")
        if len(parts) >= 2:
            return f"//{parts[0]}/{parts[1]}", parts[2:]
        return "/", parts
    if slashed.startswith("/"):
        return "/", slashed.lstrip("/").split("/")
    return ".", slashed.split("/")


def lies_outside(path: str, cwd: str | None, context: Context) -> bool:
    """Tell whether a path with an unknown part is surely outside the scope: its known folder holds no root."""
    known, _, rest = path.partition(UNKNOWN)
    if not known or ".." in rest or not context.roots or (cwd is None and not winpaths.is_abs(known)):
        return False
    folder = winpaths.join(cwd or "/", posixpath.dirname(winpaths.to_slashes(known)))
    return all(
        not is_inside(form, context.roots, root_itself_counts=True)
        and not _may_hold_a_root(form, context.roots)
        for form in (winpaths.normalize(folder), winpaths.normalize(context.resolve_real(folder)))
    )


def _may_hold_a_root(folder: str, roots: frozenset[str]) -> bool:
    for root in roots:
        cmp_folder = folder.casefold() if winpaths.is_case_insensitive(root) else folder
        cmp_root = root.casefold() if winpaths.is_case_insensitive(root) else root
        literal = _GLOB.split(cmp_root, maxsplit=1)[0]
        if f"{cmp_root}/".startswith(f"{cmp_folder.rstrip('/')}/") or (
            literal != cmp_root and cmp_folder.startswith(literal)
        ):
            return True
    return False


def change_directory(cwd: str | None, target: str) -> str | None:
    """Return the folder after `cd target`, or `None` when it cannot be known."""
    if UNKNOWN in target or (cwd is None and not winpaths.is_abs(target)):
        return None
    return winpaths.normalize(winpaths.join(cwd or "/", target))


def is_inside(path: str, roots: frozenset[str], *, root_itself_counts: bool) -> bool:
    """Tell whether `path` is under one of `roots` (a root may be a glob such as `/tmp/*job*`)."""
    for root in roots:
        insensitive = winpaths.is_case_insensitive(path) or winpaths.is_case_insensitive(root)
        cmp_path = path.casefold() if insensitive else path
        cmp_root = root.casefold() if insensitive else root
        prefix = cmp_root if cmp_root.endswith("/") else f"{cmp_root}/"
        if (
            cmp_path.startswith(prefix)
            or fnmatch.fnmatchcase(cmp_path, f"{prefix}*")
            or (root_itself_counts and (cmp_path == cmp_root or fnmatch.fnmatchcase(cmp_path, cmp_root)))
        ):
            return True
    return False
