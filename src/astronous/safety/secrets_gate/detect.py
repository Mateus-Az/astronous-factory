"""Finds values that must not leave the machine in one line of text. Pure: no files, no clock."""

import re
from dataclasses import dataclass
from typing import NamedTuple

from astronous.safety.secrets_gate.checks import Check, Checks
from astronous.safety.secrets_gate.model import MaskResult
from astronous.safety.secrets_gate.settings import RuleSpec, Settings

REDACTED = "[redacted]"


class Match(NamedTuple):
    start: int
    end: int
    rule: RuleSpec
    value: str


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

    def find(self, line: str) -> list[Match]:
        """Return the matches of a line that do not overlap; the earlier rule wins an overlap."""
        lowered = line.lower()
        candidates = [
            (match.start, order, match)
            for order, rule in enumerate(self._rules)
            if not rule.spec.needs or any(word in lowered for word in rule.spec.needs)
            for match in _matches(rule, line)
        ]
        return _without_overlaps([match for _, _, match in sorted(candidates, key=lambda item: item[:2])])

    def mask(self, line: str, extra_values: tuple[str, ...] = ()) -> MaskResult:
        """Replace every match, and every literal in `extra_values`, with a marker.

        `extra_values` must come longest first, so a value that contains another is replaced whole.
        """
        replacements, rules = 0, []
        for value in extra_values:
            occurrences = line.count(value)
            if occurrences:
                line = line.replace(value, REDACTED)
                replacements += occurrences
                rules.append("extra-value")
        pieces, position = [], 0
        for match in self.find(line):
            pieces += [line[position : match.start], f"[redacted:{match.rule.name}]"]
            position = match.end
            replacements += 1
            rules.append(match.rule.name)
        pieces.append(line[position:])
        return MaskResult("".join(pieces), replacements, tuple(rules))


def _matches(rule: _CompiledRule, line: str) -> list[Match]:
    found = []
    for hit in rule.regex.finditer(line):
        value = hit.group(rule.spec.group)
        if value and (rule.check is None or rule.check(value, line)):
            found.append(Match(hit.start(rule.spec.group), hit.end(rule.spec.group), rule.spec, value))
    return found


def _without_overlaps(ordered: list[Match]) -> list[Match]:
    kept: list[Match] = []
    for match in ordered:
        if not kept or match.start >= kept[-1].end:
            kept.append(match)
    return kept
