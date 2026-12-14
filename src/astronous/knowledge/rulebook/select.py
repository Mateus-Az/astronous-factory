"""Chooses the rules and skills for one piece of work, and says why. Pure: the same book and request, the same answer.

What a request leaves out is not used to filter: a rule for `role builder` stays when the role is unknown, and its
reason says so.
"""

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from enum import IntEnum

from astronous.knowledge.rulebook.globs import covers, depth, matches, overlaps
from astronous.knowledge.rulebook.model import ACTIVE, Book, Item, Rule, Scope
from astronous.knowledge.rulebook.precedence import breadth, subject


@dataclass(frozen=True)
class Request:
    """The work an agent is about to do. `paths` are files, folders or patterns; None and () mean unknown."""

    project: str | None = None
    role: str | None = None
    stage: str | None = None
    paths: tuple[str, ...] = ()
    provider: str | None = None


@dataclass(frozen=True)
class Chosen:
    item: Item
    reason: str


@dataclass(frozen=True)
class Selection:
    chosen: tuple[Chosen, ...]
    """In the order an agent reads them: checked rules, other rules, skills; the most specific first."""
    left_out: tuple[Chosen, ...]


class _Fit(IntEnum):
    NO = 0
    MAYBE = 1
    """Fits a part of the work, or a field of the request is unknown."""
    YES = 2


@dataclass(frozen=True)
class _Candidate:
    item: Item
    fit: _Fit
    rank: tuple[bool, int, int]
    reason: str


def select(book: Book, request: Request) -> Selection:
    """Return what an agent receives for this work, and what it does not."""
    fitting, left_out = [], []
    for item in book.items:
        candidate = _judge(item, request)
        if item.state != ACTIVE:
            left_out.append(Chosen(item, f"{item.state}; `on {item.name}` turns it on"))
        elif candidate.fit is _Fit.NO:
            left_out.append(Chosen(item, candidate.reason))
        else:
            fitting.append(candidate)
    kept, replaced = _without_replaced(fitting)
    kept.sort(key=_reading_order)
    return Selection(tuple(Chosen(one.item, one.reason) for one in kept), (*replaced, *left_out))


def could_hold(rule: Rule, request: Request) -> bool:
    """Tell whether an active rule may hold for some file of this work."""
    fit, _ = _fit(replace(rule.scope, path=()), replace(request, paths=()))
    return rule.state == ACTIVE and fit is not _Fit.NO


def governing(rules: Iterable[Rule], request: Request, path: str) -> list[Rule]:
    """Return the active rules that hold for one file of a change, after the more specific ones replaced the others."""
    whole = replace(request, paths=())
    fitting = []
    for rule in rules:
        patterns = [pattern for pattern in rule.scope.path if matches(pattern, path)]
        if rule.state != ACTIVE or (rule.scope.path and not patterns):
            continue
        fit, _ = _fit(replace(rule.scope, path=()), whole)
        if fit is not _Fit.NO:
            fitting.append(_Candidate(rule, fit, _rank(rule, patterns), ""))
    kept, _ = _without_replaced(fitting)
    return [one.item for one in kept if isinstance(one.item, Rule)]


def _judge(item: Item, request: Request) -> _Candidate:
    fit, reason = _fit(item.scope, request)
    patterns = [
        pattern
        for pattern in item.scope.path
        if not request.paths or any(overlaps(pattern, path) for path in request.paths)
    ]
    return _Candidate(item, fit, _rank(item, patterns), reason)


def _rank(item: Item, patterns: Iterable[str]) -> tuple[bool, int, int]:
    # A file of the project never replaces what the person wrote.
    return (not item.origin, breadth(item.scope), max(map(depth, patterns), default=0))


def _fit(scope: Scope, request: Request) -> tuple[_Fit, str]:
    if not scope.named():
        return _Fit.YES, "everywhere"
    fit, reasons = _Fit.YES, []
    for name, values in scope.named():
        spoken = f"{name} {' or '.join(values)}"
        one = (
            _path_fit(values, request.paths) if name == "path" else _name_fit(values, getattr(request, name))
        )
        if one is _Fit.NO:
            return _Fit.NO, f"only for {spoken}"
        fit = min(fit, one)
        is_unknown = not (request.paths if name == "path" else getattr(request, name))
        reasons.append(f"{spoken} (not given, so it stays)" if is_unknown else spoken)
    return fit, ", ".join(reasons)


def _name_fit(values: Sequence[str], asked: str | None) -> _Fit:
    if not asked:
        return _Fit.MAYBE
    return _Fit.YES if asked in values else _Fit.NO


def _path_fit(patterns: Sequence[str], paths: Sequence[str]) -> _Fit:
    if not paths:
        return _Fit.MAYBE
    if not any(overlaps(pattern, path) for pattern in patterns for path in paths):
        return _Fit.NO
    covered = all(any(covers(pattern, path) for pattern in patterns) for path in paths)
    return _Fit.YES if covered else _Fit.MAYBE


def _without_replaced(candidates: list[_Candidate]) -> tuple[list[_Candidate], list[Chosen]]:
    """Drop each rule that a more specific one, sure to hold for all of this work, replaces."""
    rivals: dict[str, list[_Candidate]] = defaultdict(list)
    for one in candidates:
        if isinstance(one.item, Rule):
            rivals[subject(one.item)].append(one)
    kept, replaced = [], []
    for one in candidates:
        winner = _winner(one, rivals[subject(one.item)]) if isinstance(one.item, Rule) else None
        if winner is None:
            kept.append(one)
        else:
            why = f"{winner.item.key} says something more specific about the same {_spoken(one.item)}"
            replaced.append(Chosen(one.item, why))
    return kept, replaced


def _winner(one: _Candidate, rivals: list[_Candidate]) -> _Candidate | None:
    stronger = [other for other in rivals if other.fit is _Fit.YES and other.rank > one.rank]
    return max(stronger, key=lambda other: other.rank, default=None)


def _spoken(item: Item) -> str:
    return subject(item).partition(" ")[0] if isinstance(item, Rule) else ""


def _reading_order(one: _Candidate) -> tuple[object, ...]:
    own, named, deep = one.rank
    is_rule = isinstance(one.item, Rule)
    is_checked = isinstance(one.item, Rule) and one.item.check is not None
    return (not is_rule, not is_checked, not own, -named, -deep, one.item.name)
