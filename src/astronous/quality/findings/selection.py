"""Decides from the changed files and the risk which reviewers run, and whether another provider is asked."""

from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass
from fnmatch import fnmatchcase
from typing import Any

from astronous.quality.findings.errors import FindingError
from astronous.quality.findings.settings import ReviewerRule, Settings
from astronous.quality.roles import RolesConfig
from astronous.quality.roles.vocabulary import RISKS


@dataclass(frozen=True)
class Choice:
    role: str
    reason: str


@dataclass(frozen=True)
class ReviewPlan:
    needed: tuple[Choice, ...]
    skipped: tuple[Choice, ...]
    second_opinion: str
    """Why another provider is asked; empty when it is not."""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def plan_reviews(
    settings: Settings, roles: RolesConfig, risk: str, files: Sequence[str], changed_lines: int
) -> ReviewPlan:
    """Choose the reviewers of a change. An unknown set of files (none given) asks for all of them."""
    _check_risk(risk)
    names = sorted(role.name for role in roles.roles.values() if role.contract == "review")
    unknown = sorted(set(settings.reviewers) - set(names))
    if unknown:
        raise FindingError(
            f"reviewers names {', '.join(unknown)}, which is not a review role of quality/roles"
        )
    needed: list[Choice] = []
    skipped: list[Choice] = []
    for name in names:
        is_needed, reason = _judge(settings.reviewers.get(name), risk, sorted(files))
        (needed if is_needed else skipped).append(Choice(name, reason))
    return ReviewPlan(
        tuple(needed), tuple(skipped), second_opinion_reason(settings, risk, files, changed_lines)
    )


def second_opinion_reason(settings: Settings, risk: str, areas: Iterable[str], changed_lines: int) -> str:
    """Return why another provider must look at this, or an empty text. `areas` are files or declared areas."""
    _check_risk(risk)
    rule = settings.second_opinion
    if risk in rule.risks:
        return f"risk {risk}"
    sensitive = _first_match(sorted(areas), rule.areas)
    if sensitive:
        return f"{sensitive} is in a sensitive area"
    if changed_lines >= rule.changed_lines:
        return f"{changed_lines} changed lines, limit {rule.changed_lines}"
    return ""


def _judge(rule: ReviewerRule | None, risk: str, files: Sequence[str]) -> tuple[bool, str]:
    if rule is None:
        return True, "the role has no rule, so it always runs"
    if not files:
        return True, "the changed files are not known"
    if risk in rule.risks:
        return True, f"risk {risk}"
    candidates = [path for path in files if not _first_match([path], rule.ignored)]
    found = _first_match(candidates, rule.files)
    if found:
        return True, f"{found} changed"
    return False, f"none of the {len(files)} changed files is of its kind"


def _first_match(paths: Iterable[str], patterns: Sequence[str]) -> str:
    return next((path for path in paths if any(_matches(path, pattern) for pattern in patterns)), "")


def _matches(path: str, pattern: str) -> bool:
    return fnmatchcase(path, pattern) or fnmatchcase(f"/{path}", pattern)


def _check_risk(risk: str) -> None:
    if risk not in RISKS:
        raise FindingError(f"risk must be one of {', '.join(RISKS)}, not {risk!r}")
