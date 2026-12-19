"""Joins findings that describe the same problem. The result does not depend on the order of the reviewers."""

import re
from collections.abc import Iterable
from itertools import combinations

from astronous.quality.findings.model import Finding
from astronous.quality.findings.proof import proof_key
from astronous.quality.findings.settings import Settings


def join_duplicates(findings: Iterable[Finding], settings: Settings) -> list[tuple[Finding, ...]]:
    """Group duplicates; in each group blocking findings come first."""
    ordered = sorted(findings, key=_order)
    group_of = list(range(len(ordered)))
    for first, second in combinations(range(len(ordered)), 2):
        if group_of[first] != group_of[second] and _is_same(ordered[first], ordered[second], settings):
            absorbed, kept = sorted((group_of[first], group_of[second]), reverse=True)
            group_of = [kept if group == absorbed else group for group in group_of]
    groups: dict[int, list[Finding]] = {}
    for finding, group in zip(ordered, group_of, strict=True):
        groups.setdefault(group, []).append(finding)
    return [tuple(group) for group in groups.values()]


def _order(finding: Finding) -> tuple[bool, str, int, str, str, str, str, str]:
    return (
        not finding.blocking,
        finding.file,
        finding.line,
        finding.anchor_kind,
        finding.anchor,
        finding.problem,
        finding.reviewer,
        finding.provider,
    )


def _is_same(first: Finding, second: Finding, settings: Settings) -> bool:
    same_proof = proof_key(first) == proof_key(second)
    if same_proof and first.anchor_kind == "reproduction":
        return True
    if first.file != second.file or abs(first.line - second.line) > settings.near_lines:
        return False
    return same_proof or _similarity(first.problem, second.problem) >= settings.similar_words


def _similarity(first: str, second: str) -> float:
    left, right = _vocabulary(first), _vocabulary(second)
    return len(left & right) / len(left | right) if left | right else 0.0


def _vocabulary(text: str) -> frozenset[str]:
    return frozenset(re.findall(r"\w{3,}", text.casefold()))
