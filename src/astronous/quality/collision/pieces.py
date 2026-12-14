"""A change cut into pieces, one per function, placed by lines of the common ancestor."""

from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from astronous.quality.collision.symbols import LineChanges


@dataclass(frozen=True)
class Line:
    raw: str
    code: str
    """The line without comments and literal text; empty when nothing else is left."""


@dataclass(frozen=True)
class Piece:
    """Lines one branch removed and added inside one function.

    `start` and `end` count gaps between ancestor lines: removing line 5 covers 4 to 5, inserting after it 5 to 5.
    """

    scope: str
    removed: tuple[Line, ...]
    added: tuple[Line, ...]
    lines: tuple[int, int]
    start: int
    end: int

    @property
    def change(self) -> tuple[object, ...]:
        """Identify the change. The same text added in another place is another change: a merge keeps both."""
        removed, added = (tuple(line.raw for line in lines) for lines in (self.removed, self.added))
        return self.scope, self.start, self.end, removed, added

    @property
    def changes_code(self) -> bool:
        return any(line.code for line in (*self.removed, *self.added))

    def distance(self, other: "Piece") -> int:
        """Return the untouched lines between two pieces; zero or less when they touch."""
        return max(self.start, other.start) - min(self.end, other.end)


@dataclass(frozen=True)
class PieceIndex:
    """Pieces sorted by position, so that neighbors are found without comparing every pair."""

    pieces: tuple[Piece, ...]
    _starts: tuple[int, ...] = field(repr=False)
    _longest: int = field(repr=False)

    @classmethod
    def of(cls, pieces: Iterable[Piece]) -> "PieceIndex":
        ordered = tuple(sorted(pieces, key=lambda piece: (piece.start, piece.end, piece.scope)))
        longest = max((piece.end - piece.start for piece in ordered), default=0)
        return cls(ordered, tuple(piece.start for piece in ordered), longest)

    def within(self, piece: Piece, lines: int) -> tuple[Piece, ...]:
        """Return the pieces at most `lines` away."""
        first = bisect_left(self._starts, piece.start - lines - self._longest)
        last = bisect_right(self._starts, piece.end + lines)
        return tuple(other for other in self.pieces[first:last] if piece.distance(other) <= lines)

    def nearest(self, piece: Piece) -> Piece:
        first = bisect_left(self._starts, piece.start - self._longest)
        last = bisect_right(self._starts, piece.end)
        around = self.pieces[max(0, first - 1) : last + 1]
        return min(around, key=piece.distance)


def line_changes(pieces: Sequence[Piece]) -> LineChanges:
    return LineChanges(
        added=tuple(line.code for piece in pieces for line in piece.added),
        removed=tuple(line.code for piece in pieces for line in piece.removed),
    )
