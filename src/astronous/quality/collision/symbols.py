"""Tells what a line does to a name: use it, switch it off, or test it. Finds changes that undo each other.

It reads one line at a time and knows nothing about types, so an opposition is a strong hint, not a proof.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache

from astronous.quality.collision.settings import SymbolRules

_FIELD = r"[A-Za-z_]\w*(?:(?:\.|->|::)[A-Za-z_]\w*)*"
_SUBSCRIPT = re.compile(r"(?<=[\w\])])\[[^\[\]]*\]")
_ATTRIBUTE = re.compile(r"(?<![\w\])])\[\[[^\[\]]*\]\]")
_ENDS_LIKE_TYPE = re.compile(r"[\w>&*]$")
_ENDS_WITH_KEYWORD = re.compile(r"\b(?:else|do|then)$")
_DECLARATION = re.compile(r"\s*(?!(?:else|do|if|for|while)\b)[\w:<>]+[\s&*]+\w+\s*[=,({]")
_EARLY_RETURN = re.compile(r"(?:else\s+)?if\b.*[):]\s*(?:\{\s*)?return\b")
_CACHED_LINES = 50_000


@dataclass(frozen=True)
class Condition:
    affirmed: frozenset[str]
    negated: frozenset[str]


@dataclass(frozen=True)
class Opposition:
    """One side undoes what the other relies on."""

    symbol: str
    action: str
    first_acts: bool
    acting_line: str
    using_line: str


class LineReader:
    """Reads lines of code already free of comments and literal text."""

    def __init__(self, rules: SymbolRules) -> None:
        self._rules = rules
        methods = "|".join(map(re.escape, sorted(rules.reset_methods))) or r"(?!)"
        functions = "|".join(map(re.escape, sorted(rules.fill_functions))) or r"(?!)"
        self._assignment = re.compile(rf"({_FIELD})\s*=\s*{rules.zero}\s*(?=[;,)]|$)")
        self._fill = re.compile(rf"\b(?:{functions})\s*\((.*),\s*{rules.zero}\s*(?:,[^,]*)?\)")
        self._method = re.compile(
            rf"({_FIELD})(?:\.|->)(?:(?:{methods})\s*\(\s*\)|fill\s*\(\s*{rules.zero}\s*\))"
        )
        self._term = re.compile(
            rf"(?:\b(?:if|elif|while|and|or)\b|&&|\|\|)\s*\(*\s*(!|not\s)?\s*({_FIELD})\s*"
            rf"((?:={{2,3}}|\bis\b)\s*{rules.zero})?\s*(?=\)|&&|\|\||[:{{]|\band\b|\bor\b|$)"
        )
        # Branches touch the same few files, so the same lines come back for every pair.
        self.used = lru_cache(_CACHED_LINES)(self._used)
        self.reset = lru_cache(_CACHED_LINES)(self._reset)
        self.condition = lru_cache(_CACHED_LINES)(self._condition)

    def _used(self, line: str) -> frozenset[str]:
        """Names the line mentions. A called method is not one: `view.items.clear()` mentions `items`."""
        plain = _without_subscripts(line)
        found = set()
        for match in re.finditer(_FIELD, plain):
            name = match[0]
            if name.split("::")[0] in self._rules.ignored_namespaces and "::" in name:
                continue
            if re.search(r"\.|->", name) and re.match(r"\s*\(", plain[match.end() :]):
                name = re.sub(r"(?:\.|->)\w+$", "", name)
            found.add(self._state_name(name))
        return frozenset(found - {""})

    def _reset(self, line: str) -> frozenset[str]:
        """Names the line switches off. `float x = 0;` declares a name, so it does not count."""
        plain = _without_subscripts(line)
        found = {
            self._state_name(match[1])
            for match in self._assignment.finditer(plain)
            if not _is_declaration(plain[: match.start()].rstrip())
        }
        for match in self._fill.finditer(plain):
            found |= self.used(match[1])
        found |= {self._state_name(match[1]) for match in self._method.finditer(plain)}
        if _EARLY_RETURN.match(plain):
            found |= self.condition(plain).affirmed
        return frozenset(found - {""})

    def _condition(self, line: str) -> Condition:
        """Names that stand alone as a term of a condition."""
        affirmed: set[str] = set()
        negated: set[str] = set()
        for match in self._term.finditer(_without_subscripts(line)):
            (negated if bool(match[1]) != bool(match[3]) else affirmed).add(self._state_name(match[2]))
        return Condition(frozenset(affirmed - {""}), frozenset(negated - {""}))

    def _state_name(self, field: str) -> str:
        """Return the last part of a field, or an empty string when it cannot be shared state."""
        name = re.split(r"\.|->|::", field)[-1]
        is_noise = len(name) < 3 or name in self._rules.reserved or self._rules.ignored.match(name)
        return "" if is_noise else name


def find_opposition(first: "LineChanges", second: "LineChanges", reader: LineReader) -> Opposition | None:
    """Return the first name that one side resets, negates or removes while the other relies on it."""
    sides = _Intent(first, reader), _Intent(second, reader)
    for first_acts in (True, False):
        acting, relying = sides if first_acts else sides[::-1]
        if found := _undone_by(acting, relying, reader):
            symbol, action, line = found
            used = relying.affirmed if action == "inverts the condition on" else relying.uses
            return Opposition(symbol, action, first_acts, line, used[symbol])
    return None


@dataclass(frozen=True)
class LineChanges:
    """Lines one side added and removed in the place where both meet."""

    added: tuple[str, ...]
    removed: tuple[str, ...]


class _Intent:
    """What one side wants from each name it touches."""

    def __init__(self, changes: LineChanges, reader: LineReader) -> None:
        self.changes = changes
        self.uses: dict[str, str] = {}
        self.affirmed: dict[str, str] = {}
        self.negated: set[str] = set()
        for line in changes.added:
            for symbol in reader.used(line) - reader.reset(line):
                self.uses.setdefault(symbol, line)
            condition = reader.condition(line)
            self.negated |= condition.negated
            for symbol in condition.affirmed:
                self.affirmed.setdefault(symbol, line)
        self.kept = _union(map(reader.used, changes.added))
        self.gone = _union(map(reader.used, changes.removed)) - self.kept


def _undone_by(acting: _Intent, relying: _Intent, reader: LineReader) -> tuple[str, str, str] | None:
    for line in acting.changes.added:
        if symbols := reader.reset(line) & relying.uses.keys():
            return min(symbols), "resets", line
        if symbols := reader.condition(line).negated & (relying.affirmed.keys() - relying.negated):
            return min(symbols), "inverts the condition on", line
    for line in acting.changes.removed:
        if symbols := reader.used(line) & (acting.gone - relying.gone) & relying.uses.keys():
            return min(symbols), "removes", line
    return None


def _union(groups: Iterable[frozenset[str]]) -> frozenset[str]:
    return frozenset().union(*groups)


def _without_subscripts(line: str) -> str:
    line, previous = _ATTRIBUTE.sub("", line), None
    while line != previous:
        previous, line = line, _SUBSCRIPT.sub("", line)
    return line


def _is_declaration(before: str) -> bool:
    """Tell whether a name follows its type, directly or later in a list: `bool a = true, b = false;`."""
    if _ENDS_LIKE_TYPE.search(before):
        return not _ENDS_WITH_KEYWORD.search(before)
    return bool(_DECLARATION.match(re.split(r"[;{}]", before)[-1]))
