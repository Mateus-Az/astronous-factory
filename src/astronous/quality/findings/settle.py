"""Settles one round of reviews: refuse, join, confirm, ask another provider, and decide the verdict.

Evidence decides, not the number of votes. It stores nothing and starts no process by itself.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace

from astronous.common.errors import AdapterError
from astronous.quality.findings.advice import REVIEW, Adviser, Question, other_provider
from astronous.quality.findings.checking import Checker
from astronous.quality.findings.errors import FindingError
from astronous.quality.findings.grouping import join_duplicates
from astronous.quality.findings.history import History
from astronous.quality.findings.intake import Reading, read_review
from astronous.quality.findings.model import (
    APPROVE,
    CHANGES,
    CONFIRMED,
    DOUBT,
    INCONCLUSIVE,
    JOINED,
    PERSON,
    REFUSED,
    STATUSES,
    Assessment,
    Change,
    Disagreement,
    Finding,
    Item,
    Member,
    Opinion,
    Outcome,
    Review,
)
from astronous.quality.findings.proof import digest, proof_key
from astronous.quality.findings.selection import second_opinion_reason
from astronous.quality.findings.settings import Settings
from astronous.quality.findings.tree import Tree
from astronous.quality.roles import RolesConfig


@dataclass(frozen=True)
class Case:
    """The facts of a round. Give every review of the commit together."""

    request: str
    risk: str
    requirement: str
    change: Change
    reviews: tuple[Review, ...]


@dataclass(frozen=True)
class Tools:
    change_tree: Tree
    base_tree: Tree
    roles: RolesConfig
    adviser: Adviser | None
    monotonic: Callable[[], float]


def settle(case: Case, history: History, settings: Settings, tools: Tools) -> Outcome:
    """Return the fate of every finding and the verdict of the round.

    Raises:
        FindingError: There is no review, two are from the same reviewer, or one is unusable.
    """
    readings = _read_all(case, tools.roles)
    opinion, second = _second_opinion(case, readings, settings, tools)
    readings = sorted(
        [*readings, *second], key=lambda reading: (reading.review.role, reading.review.provider)
    )
    findings = [finding for reading in readings for finding in reading.findings]
    if len(findings) > settings.max_findings:
        raise FindingError(f"{len(findings)} findings, limit {settings.max_findings}; raise max_findings")
    checker = Checker(
        request=case.request,
        requirement=case.requirement,
        change=case.change,
        change_tree=tools.change_tree,
        base_tree=tools.base_tree,
        settings=settings,
        closed=history.closed_evidence(),
        adviser=tools.adviser,
        monotonic=tools.monotonic,
    )
    checked = [_check_group(group, checker) for group in join_duplicates(findings, settings)]
    items = [_hand_over(item, history, settings.person_after) for item in checked]
    items += [_refused_item(finding, reason) for reading in readings for finding, reason in reading.refused]
    items.sort(key=lambda item: (STATUSES.index(item.status), not item.blocking, item.finding.file, item.id))
    verdict, reasons = _decide(items, readings, opinion)
    return Outcome(
        case.request,
        case.change.commit,
        verdict,
        reasons,
        tuple(items),
        opinion,
        _disagreements(readings, verdict),
    )


def _read_all(case: Case, roles: RolesConfig) -> list[Reading]:
    names = [(review.role, review.provider) for review in case.reviews]
    if not names:
        raise FindingError("there is no review to settle; pass at least one")
    if len(set(names)) != len(names):
        raise FindingError("two reviews come from the same role and provider; keep the newest")
    return [read_review(review, roles, case.change.commit) for review in sorted(case.reviews, key=repr)]


def _second_opinion(
    case: Case, readings: Sequence[Reading], settings: Settings, tools: Tools
) -> tuple[Opinion | None, list[Reading]]:
    because = second_opinion_reason(settings, case.risk, case.change.files, case.change.changed_lines)
    if not because:
        return None, []
    role = settings.second_opinion.role
    given = [reading for reading in readings if tools.roles.role(reading.review.role).name == role]
    if len({reading.review.provider for reading in given}) > 1:
        last = given[-1]
        return Opinion(REVIEW, because, last.review.provider, last.verdict, "given with the reviews"), []
    used = {reading.review.provider for reading in given} or {reading.review.provider for reading in readings}
    provider = other_provider(settings.advisers, used)
    if tools.adviser is None or not provider:
        reason = "not asked: no other provider is configured; set advisers"
        return Opinion(REVIEW, because, "", "", reason), []
    subject = {
        "risk": case.risk,
        "requirement": case.requirement,
        "base": case.change.base,
        "commit": case.change.commit,
        "files": sorted(case.change.files),
    }
    answer_format = f"the verdict format of the role {role}, with reviewed_sha"
    question = Question(REVIEW, provider, role, case.request, subject, answer_format)
    try:
        reading = read_review(
            Review(role, provider, tools.adviser.ask(question)), tools.roles, case.change.commit
        )
    except (AdapterError, FindingError) as error:
        return Opinion(REVIEW, because, provider, "", f"no valid answer: {error}"), []
    return Opinion(REVIEW, because, provider, reading.verdict, "asked by this round"), [reading]


def _check_group(group: Sequence[Finding], checker: Checker) -> Item:
    """Check the proofs of duplicates until a blocking one holds; the others then ride with it."""
    results: list[tuple[Finding, Assessment | None]] = []
    is_settled = False
    for finding in group:
        result = None if is_settled else checker.assess(finding)
        is_settled = is_settled or (result is not None and result.status == CONFIRMED)
        results.append((finding, result))
    finding, best = min(
        ((finding, result) for finding, result in results if result is not None),
        key=lambda pair: STATUSES.index(pair[1].status),
    )
    # A blocking copy nobody could check keeps its weight; one whose proof was turned down does not.
    counted = (best.status, INCONCLUSIVE)
    blocking = any(finding.blocking for finding, result in results if result and result.status in counted)
    members = tuple(_member(finding, result) for finding, result in results)
    return Item(best.evidence[:12], best.status, blocking, best.reason, best.by, finding, members)


def _member(finding: Finding, result: Assessment | None) -> Member:
    return Member(
        finding.reviewer,
        finding.provider,
        result.status if result else JOINED,
        result.reason if result else "the same problem was already confirmed",
        result.evidence if result else "",
        proof_key(finding),
        finding.problem,
    )


def _hand_over(item: Item, history: History, person_after: int) -> Item:
    if item.status != CONFIRMED or not item.blocking:
        return item
    times = history.failures({member.key for member in item.members}) + 1
    if times < person_after:
        return item
    return replace(item, status=PERSON, reason=f"confirmed on {times} commits; {item.reason}")


def _refused_item(finding: Finding, reason: str) -> Item:
    evidence = digest(finding.reviewer, finding.provider, finding.file, finding.line, finding.problem)
    member = Member(finding.reviewer, finding.provider, REFUSED, reason, "", evidence, finding.problem)
    return Item(evidence[:12], REFUSED, finding.blocking, reason, "code", finding, (member,))


def _decide(
    items: Sequence[Item], readings: Sequence[Reading], opinion: Opinion | None
) -> tuple[str, tuple[str, ...]]:
    blocking: Mapping[str, list[str]] = {
        status: [
            f"{item.id} {item.finding.file}: {item.reason}"
            for item in items
            if item.blocking and item.status == status
        ]
        for status in (PERSON, CONFIRMED, INCONCLUSIVE)
    }
    if blocking[PERSON]:
        return DOUBT, tuple(f"a person must decide: {text}" for text in blocking[PERSON])
    if blocking[CONFIRMED]:
        return CHANGES, tuple(f"confirmed: {text}" for text in blocking[CONFIRMED])
    doubts = [f"not settled: {text}" for text in blocking[INCONCLUSIVE]]
    doubts += [
        f"{reading.review.role} of {reading.review.provider} is in doubt"
        for reading in readings
        if reading.verdict == DOUBT
    ]
    if opinion and opinion.provider and not opinion.verdict:
        doubts.append(f"the second opinion is missing: {opinion.reason}")
    if doubts:
        return DOUBT, tuple(doubts)
    return APPROVE, ("no blocking finding stands",)


def _disagreements(readings: Sequence[Reading], settled: str) -> tuple[Disagreement, ...]:
    by_role: dict[str, dict[str, str]] = {}
    for reading in readings:
        by_role.setdefault(reading.review.role, {})[reading.review.provider] = reading.verdict
    return tuple(
        Disagreement(role, verdicts, settled)
        for role, verdicts in by_role.items()
        if len(set(verdicts.values())) > 1
    )
