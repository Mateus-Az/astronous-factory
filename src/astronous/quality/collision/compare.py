"""Classifies what two branches did to the same file. Pure: no Git, no clock, no files."""

import hashlib
import re
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass

from astronous.quality.collision import model
from astronous.quality.collision.model import Collision
from astronous.quality.collision.pieces import Piece, PieceIndex, line_changes
from astronous.quality.collision.settings import Settings
from astronous.quality.collision.symbols import LineReader, Opposition, find_opposition

_EVIDENCE_LENGTH = 400
_ADVICE_BRANCHES = (
    "Agree on who owns this place before the next commit; whoever lands second merges the other branch "
    "and keeps the effect of both."
)
_ADVICE_BASE = (
    "The base already has the other change: merge it into your branch now and keep the effect of both sides."
)


@dataclass(frozen=True)
class SharedFile:
    """One file changed by both sides. An opaque file has no readable lines, so it has no pieces."""

    path: str
    sides: tuple[str, str]
    first: tuple[Piece, ...] = ()
    second: tuple[Piece, ...] = ()
    opaque: bool = False

    def without_identical_changes(self) -> "SharedFile":
        """Drop changes both sides made alike, such as the same fix or work one received from the other."""
        same = {piece.change for piece in self.first} & {piece.change for piece in self.second}
        return SharedFile(
            self.path,
            self.sides,
            tuple(piece for piece in self.first if piece.change not in same),
            tuple(piece for piece in self.second if piece.change not in same),
            self.opaque,
        )


@dataclass(frozen=True)
class _Place:
    """Pieces of both sides that meet: in one function, or close together when no function is known."""

    file: SharedFile
    scope: str
    first: tuple[Piece, ...]
    second: tuple[Piece, ...]


class Classifier:
    """Reports the most serious collision of each place."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._reader = LineReader(settings.symbols)

    def may_conflict(self, file: SharedFile) -> bool:
        """Tell whether simulating the merge can add anything; most shared files are edited far apart."""
        if file.opaque or not file.first or not file.second:
            return True  # a side that only changed blank lines still conflicts in Git when the other touches them
        close = self._pairs_in_conflict_range(file)
        if self._settings.append_only_rule(file.path):
            return any(piece.removed or other.removed for piece, other in close)
        return any(True for _ in close)

    def _pairs_in_conflict_range(self, file: SharedFile) -> Iterator[tuple[Piece, Piece]]:
        index = PieceIndex.of(file.second)
        for piece in file.first:
            for other in index.within(piece, self._settings.conflict_lines):
                yield piece, other

    def classify(self, file: SharedFile, git_conflict: bool) -> list[Collision]:
        """Return the collisions in a file that `git_conflict` says Git can or cannot merge."""
        if file.opaque:
            whole = _Place(file, "", (), ())
            return [_collision(model.GIT_CONFLICT, whole)] if git_conflict else []
        if not file.first or not file.second:
            whole = _Place(file, "", (), ())
            return [_collision(model.GIT_CONFLICT, whole)] if git_conflict else []
        if rule := self._settings.append_only_rule(file.path):
            return self._classify_list(file, rule.entry, git_conflict)
        found = [self._classify_place(place, git_conflict) for place in self._places(file, git_conflict)]
        apart = _Place(file, "", file.first, file.second)
        if not any(piece.changes_code for piece in (*file.first, *file.second)):
            return [collision for collision in found if collision]  # comments alone raise no warning
        return [collision for collision in found if collision] or [_collision(model.SAME_FILE, apart)]

    def _places(self, file: SharedFile, git_conflict: bool) -> list[_Place]:
        index = PieceIndex.of(file.second)
        ours, theirs = _by_scope(file.first), _by_scope(index.pieces)
        pairs = {scope: (ours[scope], theirs[scope]) for scope in ours.keys() & theirs.keys() if scope}
        for piece in file.first:
            for other in self._close_by(piece, index, git_conflict):
                if piece.scope != other.scope or not piece.scope:
                    first, second = pairs.setdefault("", ({}, {}))
                    first[id(piece)] = piece
                    second[id(other)] = other
        return [
            _Place(file, scope, tuple(first.values()), tuple(second.values()))
            for scope, (first, second) in sorted(pairs.items())
        ]

    def _close_by(self, piece: Piece, index: PieceIndex, git_conflict: bool) -> Iterable[Piece]:
        """Find neighbors in another function only through Git, and by distance when one side has no function."""
        near_lines, conflict_lines = self._settings.near_lines, self._settings.conflict_lines
        for other in index.within(piece, max(near_lines, conflict_lines)):
            distance = piece.distance(other)
            near = distance <= near_lines and not (piece.scope and other.scope)
            if near or (git_conflict and distance <= conflict_lines):
                yield other

    def _classify_place(self, place: _Place, git_conflict: bool) -> Collision | None:
        conflicts = git_conflict and _any_within(place, self._settings.conflict_lines)
        if self._settings.language_of(place.file.path) and (
            opposition := find_opposition(line_changes(place.first), line_changes(place.second), self._reader)
        ):
            return _opposite_change(place, opposition, conflicts)
        if conflicts:
            return _collision(model.GIT_CONFLICT, place)
        both_change_code = all(
            any(piece.changes_code for piece in pieces) for pieces in (place.first, place.second)
        )
        # The base keeps moving: a change far away in the same long function is no news for a branch.
        is_close = model.BASE not in place.file.sides or _any_within(place, self._settings.near_lines)
        return _collision(model.SAME_SCOPE, place) if both_change_code and is_close else None

    def _classify_list(self, file: SharedFile, entry: re.Pattern[str], git_conflict: bool) -> list[Collision]:
        # A merge that keeps both additions would keep a repeated entry twice, however far apart.
        if repeated := _entries(file.first, entry) & _entries(file.second, entry):
            first, second = (
                tuple(piece for piece in pieces if repeated & _entries((piece,), entry))
                for pieces in (file.first, file.second)
            )
            place = _Place(file, "", first, second)
            return [_collision(model.DUPLICATE_ENTRY, place, tuple(sorted(repeated)))]
        if git_conflict and self.may_conflict(file):
            return [_collision(model.GIT_CONFLICT, _Place(file, "", file.first, file.second))]
        return []


def _by_scope(pieces: Iterable[Piece]) -> dict[str, dict[int, Piece]]:
    groups: dict[str, dict[int, Piece]] = {}
    for piece in pieces:
        groups.setdefault(piece.scope, {})[id(piece)] = piece
    return groups


def _any_within(place: _Place, lines: int) -> bool:
    index = PieceIndex.of(place.second)
    return any(index.within(piece, lines) for piece in place.first)


def _entries(pieces: Sequence[Piece], entry: re.Pattern[str]) -> set[str]:
    matches = (entry.match(line.raw) for piece in pieces for line in piece.added)
    return {name for match in matches if match for name in match.groups() if name}


def _opposite_change(place: _Place, opposition: Opposition, conflicts: bool) -> Collision:
    first, second = place.file.sides
    actor, other = (first, second) if opposition.first_acts else (second, first)
    summary = f"{actor} {opposition.action} `{opposition.symbol}`, which {other} uses, in {_where(place)}"
    return _collision(
        model.OPPOSITE_CHANGE,
        place,
        (opposition.symbol,),
        summary=summary + (" (Git also reports a conflict)" if conflicts else ""),
        evidence={actor: opposition.acting_line, other: opposition.using_line},
    )


def _collision(
    kind: str,
    place: _Place,
    symbols: tuple[str, ...] = (),
    summary: str | None = None,
    evidence: dict[str, str] | None = None,
) -> Collision:
    first, second = place.file.sides
    ours, theirs = _nearest_first(place.first, place.second)
    shown = evidence or {first: _evidence(ours), second: _evidence(theirs)}
    shown = {name: printable(shown[name])[:_EVIDENCE_LENGTH] for name in (first, second)}
    path, names = printable(place.file.path), tuple(map(printable, symbols))
    identity = "\0".join((first, second, path, place.scope, kind, *names, *shown.values()))
    return Collision(
        key=hashlib.sha256(identity.encode()).hexdigest()[:16],
        kind=kind,
        severity=model.SEVERITY_OF[kind],
        sides=(first, second),
        path=path,
        scope=place.scope,
        symbols=names,
        lines={first: ours[0].lines if ours else None, second: theirs[0].lines if theirs else None},
        evidence=shown,
        summary=printable(summary or _summary(kind, place, symbols)),
        advice=_ADVICE_BASE if model.BASE in place.file.sides else _ADVICE_BRANCHES,
    )


def printable(text: str) -> str:
    """Replace bytes that are not UTF-8, which Git allows in paths and content and JSON does not."""
    return text.encode(errors="replace").decode()


def _summary(kind: str, place: _Place, symbols: tuple[str, ...]) -> str:
    both = " and ".join(place.file.sides)
    return {
        model.GIT_CONFLICT: f"{both} changed the same lines of {_where(place)}",
        model.SAME_SCOPE: f"{both} are editing the same part of {_where(place)}",
        model.DUPLICATE_ENTRY: f"{both} add the same entry to {place.file.path}: {', '.join(symbols)}",
        model.SAME_FILE: f"{both} are editing distant parts of {place.file.path}",
    }[kind]


def _where(place: _Place) -> str:
    return f"{place.file.path}, {place.scope}" if place.scope else place.file.path


def _nearest_first(
    first: tuple[Piece, ...], second: tuple[Piece, ...]
) -> tuple[tuple[Piece, ...], tuple[Piece, ...]]:
    """Put the closest pair in front, so the evidence shows where the sides meet."""
    if not first or not second:
        return first, second
    index = PieceIndex.of(second)
    ours = min(first, key=lambda piece: piece.distance(index.nearest(piece)))
    return (ours, *first), (index.nearest(ours), *second)


def _evidence(pieces: Sequence[Piece]) -> str:
    lines = [line for piece in pieces for line in (piece.added or piece.removed) if line.raw.strip()]
    chosen = [line for line in lines if line.code] or lines
    return "\n".join(dict.fromkeys(line.raw.strip() for line in chosen))
