"""Reads commits of one repository: what changed, where, and whether two of them merge."""

import hashlib
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from astronous.quality.collision.git import Git, Place
from astronous.quality.collision.model import UnreadableBranchError
from astronous.quality.collision.settings import Settings
from astronous.quality.collision.source import Source, read_source

_HUNK = re.compile(r"@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")
# The user's own Git configuration must not change what a hunk looks like.
_PLAIN = ("--no-renames", "--no-ext-diff", "--no-textconv", "--no-color", "--no-relative")
_SAME_HUNKS = ("-U0", "--inter-hunk-context=0", "--diff-algorithm=myers", "--indent-heuristic")
# A source holds every line of a file; a few files cover the comparison of one branch with its neighbors.
_CACHED_SOURCES = 32


@dataclass(frozen=True)
class Hunk:
    """One block of `git diff -U0`. Line numbers are the ones Git prints."""

    old_line: int
    removed: tuple[str, ...]
    new_line: int
    added: tuple[str, ...]


class Repository:
    """Comparisons between commits. Temporary objects live in `scratch`."""

    def __init__(self, place: Place, scratch: Path, settings: Settings) -> None:
        common_dir = place.common_dir
        identity = hashlib.sha256(os.fsencode(common_dir)).hexdigest()[:16]
        objects = scratch / f"objects-{identity}"
        objects.mkdir(exist_ok=True)
        self.common_dir = common_dir
        self.objects = objects
        self._settings = settings
        self._git = self.git_at(place.top)
        self.source = lru_cache(_CACHED_SOURCES)(self._source)
        self.hunks = lru_cache(None)(self._hunks)
        self.changed_files = lru_cache(None)(self._changed_files)
        self.fork_points = lru_cache(None)(self._fork_points)
        self.own_commits = lru_cache(None)(self._own_commits)
        self.contains = lru_cache(None)(self._contains)
        self.base = lru_cache(None)(self._base)

    def git_at(self, path: Path) -> Git:
        return Git(path, self._settings.git_timeout_seconds, self.common_dir, self.objects)

    def _fork_points(self, base: str, commit: str) -> tuple[str, ...]:
        """Return every best common ancestor. There is more than one after merges in both directions.

        Raises:
            UnreadableBranchError: The commits share no history.
        """
        found = self._git.run("merge-base", "--all", base, commit, accept=(0, 1)).split()
        if not found:
            raise UnreadableBranchError("no common ancestor; the branches have unrelated histories")
        return tuple(found)

    def _own_commits(self, commit: str) -> frozenset[str]:
        """Return the commits that only this side has, not the base."""
        return frozenset(self._git.run("rev-list", commit, f"^{self.base()}").split())

    def conflicting_files(self, first: str, second: str) -> frozenset[str]:
        """Merge two commits in memory and return the files Git could not join."""
        output = self._git.run(
            "merge-tree", "--write-tree", "--no-messages", "--name-only", "-z", first, second, accept=(0, 1)
        )
        return frozenset(output.split("\0")[1:]) - {""}

    def _base(self) -> str:
        for reference in self._settings.base_refs:
            if commit := self._git.resolve(reference):
                return commit
        raise UnreadableBranchError(f"no base branch found; looked for {', '.join(self._settings.base_refs)}")

    def _contains(self, commit: str) -> bool:
        return self._git.resolve(commit) is not None

    def _changed_files(self, old: str, new: str) -> frozenset[str]:
        return self._git.paths("diff", *_PLAIN, "--name-only", "-z", old, new)

    def _source(self, commit: str, path: str) -> Source:
        # 128: the file does not exist in that commit.
        text = self._git.run("cat-file", "blob", f"{commit}:{path}", accept=(0, 128))
        return read_source(text, path, self._settings)

    def _hunks(self, old: str, new: str, path: str) -> tuple[Hunk, ...]:
        return _parse_hunks(self._git.run("diff", *_SAME_HUNKS, *_PLAIN, old, new, "--", path).split("\n"))


def _parse_hunks(lines: Sequence[str]) -> tuple[Hunk, ...]:
    hunks: list[tuple[int, list[str], int, list[str]]] = []
    inside = False  # Header lines of a file section are not code, even when they start with `-` or `+`.
    for line in lines:
        if line.startswith("diff --git "):
            inside = False
        elif match := _HUNK.match(line):
            hunks.append((int(match[1]), [], int(match[2]), []))
            inside = True
        elif inside and line[:1] == "-":
            hunks[-1][1].append(line[1:])
        elif inside and line[:1] == "+":
            hunks[-1][3].append(line[1:])
    return tuple(Hunk(old, tuple(removed), new, tuple(added)) for old, removed, new, added in hunks)
