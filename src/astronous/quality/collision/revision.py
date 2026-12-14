"""One side of a comparison: a branch, or the base, with the changes that are really its own."""

from collections.abc import Iterator
from functools import lru_cache

from astronous.quality.collision.pieces import Line, Piece
from astronous.quality.collision.repository import Hunk, Repository
from astronous.quality.collision.source import Source


class Revision:
    """A commit and the points where it left the base. The base itself has none."""

    def __init__(
        self, name: str, repository: Repository, commit: str, fork_points: tuple[str, ...] = ()
    ) -> None:
        self.name = name
        self.repository = repository
        self.commit = commit
        self.fork_points = fork_points
        self.pieces = lru_cache(None)(self._pieces)

    @property
    def is_base(self) -> bool:
        return not self.fork_points

    def files_since(self, ancestor: str) -> frozenset[str]:
        """Return the files this side changed. With several fork points, a change must differ from all of them."""
        points = self.fork_points or (ancestor,)
        return frozenset.intersection(
            *(self.repository.changed_files(point, self.commit) for point in points)
        )

    def is_opaque(self, path: str, ancestor: str) -> bool:
        """Tell whether a changed file shows no lines: binary content or only a new mode."""
        return not self.repository.hunks(ancestor, self.commit, path)

    def _pieces(self, path: str, ancestor: str) -> tuple[Piece, ...]:
        old = self.repository.source(ancestor, path)
        new = self.repository.source(self.commit, path)
        own = _OwnLines(
            [
                self.repository.hunks(point, self.commit, path)
                for point in self.fork_points
                if point != ancestor
            ]
        )
        return tuple(
            piece
            for hunk in self.repository.hunks(ancestor, self.commit, path)
            for piece in _split_by_scope(hunk, old, new, own)
        )


def common_ancestor(ours: Revision, theirs: Revision) -> str:
    """Return the best common ancestor of two sides, asking Git once per branch and not once per pair."""
    repository = ours.repository
    if theirs.is_base:
        return ours.fork_points[0]
    commits = ours.commit, theirs.commit
    is_simple = len(ours.fork_points) == len(theirs.fork_points) == 1
    if is_simple and repository.own_commits(commits[0]).isdisjoint(repository.own_commits(commits[1])):
        # With no work in common outside the base, all they share is what their fork points share.
        commits = ours.fork_points[0], theirs.fork_points[0]
    return repository.fork_points(*commits)[0]


class _OwnLines:
    """Leaves out lines a branch only received from the base through a merge."""

    def __init__(self, other_diffs: list[tuple[Hunk, ...]]) -> None:
        self._added = [
            {hunk.new_line + offset for hunk in hunks for offset in range(len(hunk.added))}
            for hunks in other_diffs
        ]
        self._removed = [{line for hunk in hunks for line in hunk.removed} for hunks in other_diffs]

    def added(self, number: int) -> bool:
        return all(number in lines for lines in self._added)

    def removed(self, text: str) -> bool:
        return all(text in lines for lines in self._removed)


def _split_by_scope(hunk: Hunk, old: Source, new: Source, own: _OwnLines) -> Iterator[Piece]:
    removed: dict[str, list[tuple[int, Line]]] = {}
    added: dict[str, list[Line]] = {}
    for number, text in enumerate(hunk.removed, hunk.old_line):
        if own.removed(text):
            removed.setdefault(old.scope_at(number), []).append((number, Line(text, old.code_at(number))))
    for number, text in enumerate(hunk.added, hunk.new_line):
        if own.added(number):
            added.setdefault(new.scope_at(number), []).append(Line(text, new.code_at(number)))
    for scope in dict.fromkeys((*removed, *added)):
        gone = removed.get(scope, [])
        lines = tuple(line for _, line in gone)
        fresh = tuple(added.get(scope, ()))
        if any(line.raw.strip() for line in (*lines, *fresh)):
            yield _place(hunk, scope, [number for number, _ in gone], lines, fresh)


def _place(
    hunk: Hunk, scope: str, numbers: list[int], removed: tuple[Line, ...], added: tuple[Line, ...]
) -> Piece:
    if numbers:
        first, last = numbers[0], numbers[-1]
        return Piece(scope, removed, added, (first, last), first - 1, last)
    if hunk.removed:
        first, last = hunk.old_line, hunk.old_line + len(hunk.removed) - 1
        return Piece(scope, removed, added, (first, last), first - 1, last)
    return Piece(scope, removed, added, (hunk.old_line, hunk.old_line), hunk.old_line, hunk.old_line)
