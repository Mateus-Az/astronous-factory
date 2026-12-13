"""Finds values that must not leave the machine in lines of text. Pure: no files, no clock."""

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import NamedTuple

from astronous.safety.secrets_gate.checks import Check, Checks
from astronous.safety.secrets_gate.model import MaskResult
from astronous.safety.secrets_gate.settings import RuleSpec, Settings

REDACTED = "[redacted]"
MAX_CONTINUATION_LINES = 400
"""A value of many lines, such as a private key, is followed this far; the largest common key has about 250 lines."""


class Match(NamedTuple):
    start: int
    end: int
    rule: RuleSpec
    value: str


class Place(NamedTuple):
    """Where a line is: a commit, a path and a line number."""

    commit: str
    path: str
    number: int

    def follows(self, other: "Place") -> bool:
        return (self.commit, self.path, self.number - 1) == other


@dataclass(frozen=True)
class _CompiledRule:
    spec: RuleSpec
    regex: re.Pattern[str]
    check: Check | None


class Detector:
    """All rules of the settings, with one threshold for what counts as a literal credential."""

    def __init__(self, settings: Settings, min_literal_length: int) -> None:
        checks = Checks(settings.checks, min_literal_length)
        self._rules = tuple(
            _CompiledRule(spec, re.compile(spec.pattern), checks.named(spec.check)) for spec in settings.rules
        )
        self._rank = {spec.name: order for order, spec in enumerate(settings.rules)}
        needs = sorted({word for spec in settings.rules for word in spec.needs})
        every_rule_has_needs = all(spec.needs for spec in settings.rules)
        self._any_need = (
            re.compile("|".join(map(re.escape, needs))) if every_rule_has_needs and needs else None
        )

    def find(self, line: str) -> list[Match]:
        """Return the blocking matches of a line that do not overlap; the earlier rule wins an overlap.

        A rule that only masks is left out, so the text it covers cannot hide a secret inside it.
        """
        kept: list[Match] = []
        for match in sorted(self.all_matches(line), key=lambda found: self._rank[found.rule.name]):
            if not match.rule.mask_only and all(match.end <= m.start or match.start >= m.end for m in kept):
                kept.append(match)
        return sorted(kept, key=lambda found: found.start)

    def scan(self, lines: Iterable[tuple[Place, str]]) -> Iterator[tuple[Place, Match]]:
        """Yield the matches of many lines, in order.

        A match whose rule has `continues` takes the lines after it into its value, so two keys that start with the
        same header have different fingerprints. Those lines are still searched on their own.
        """
        held: list[tuple[Place, Match]] = []
        value: list[str] = []
        previous: Place | None = None
        for place, text in lines:
            goes_on = (
                previous is not None
                and place.follows(previous)
                and len(value) < MAX_CONTINUATION_LINES
                and _continues(held[0][1].rule, text)
            )
            if not goes_on:
                yield from _completed(held, value)
                held, value, previous = [], [], None
            matches = self.find(text)
            if goes_on:
                value.append(text.strip())
                previous = place
                held += [(place, match) for match in matches]
            elif matches and matches[-1].rule.continues:
                yield from ((place, match) for match in matches[:-1])
                held, previous = [(place, matches[-1])], place
            else:
                yield from ((place, match) for match in matches)
        yield from _completed(held, value)

    def all_matches(self, line: str) -> list[Match]:
        """Return every match of a line, those that overlap included, by position and then by rule order."""
        lowered = line.lower()
        if self._any_need and not self._any_need.search(lowered):
            return []
        candidates = [
            (match.start, order, match)
            for order, rule in enumerate(self._rules)
            if not rule.spec.needs or any(word in lowered for word in rule.spec.needs)
            for match in _matches(rule, line)
        ]
        return [match for _, _, match in sorted(candidates, key=lambda item: item[:2])]


class Masker:
    """Replaces every match, and every literal in `extra_values`, with a marker, line after line of one text.

    It remembers when a value goes on in the next line. Of two matches that overlap, the text of both is replaced.
    `extra_values` must come longest first, so a value that contains another is replaced whole.
    """

    def __init__(self, detector: Detector, extra_values: tuple[str, ...] = ()) -> None:
        self._detector = detector
        self._extra_values = extra_values
        self._open_rule: RuleSpec | None = None
        self._lines_left = 0

    def mask(self, line: str) -> MaskResult:
        content = line.rstrip("\r\n")
        if self._open_rule and self._lines_left and _continues(self._open_rule, content):
            self._lines_left -= 1
            if not content.strip():
                return MaskResult(line, 0, ())
            ending = line[len(content) :]
            return MaskResult(_marker(self._open_rule) + ending, 1, (self._open_rule.name,))
        line, replacements, rules = self._without_extra_values(line)
        matches = self._detector.all_matches(line)
        pieces: list[str] = []
        position = 0
        for match in matches:
            if match.start >= position:
                pieces += [line[position : match.start], _marker(match.rule)]
                replacements += 1
                rules.append(match.rule.name)
            position = max(position, match.end)
        pieces.append(line[position:])
        self._open_rule = next((match.rule for match in reversed(matches) if match.rule.continues), None)
        self._lines_left = MAX_CONTINUATION_LINES
        return MaskResult("".join(pieces), replacements, tuple(rules))

    def _without_extra_values(self, line: str) -> tuple[str, int, list[str]]:
        replacements = 0
        rules: list[str] = []
        for value in self._extra_values:
            occurrences = line.count(value)
            if occurrences:
                line = line.replace(value, REDACTED)
                replacements += occurrences
                rules.append("extra-value")
        return line, replacements, rules


def _matches(rule: _CompiledRule, line: str) -> list[Match]:
    found = []
    for hit in rule.regex.finditer(line):
        value = hit.group(rule.spec.group)
        if value and (rule.check is None or rule.check(value, line)):
            found.append(Match(hit.start(rule.spec.group), hit.end(rule.spec.group), rule.spec, value))
    return found


def _continues(rule: RuleSpec, text: str) -> bool:
    return re.search(rule.continues, text) is not None


def _completed(held: list[tuple[Place, Match]], value: list[str]) -> list[tuple[Place, Match]]:
    if not held:
        return []
    (place, first), *others = held
    whole = "\n".join([first.value, *filter(None, value)])
    return [(place, first._replace(value=whole)), *others]


def _marker(rule: RuleSpec) -> str:
    return f"[redacted:{rule.name}]"
