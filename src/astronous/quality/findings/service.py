"""The two entry points for a caller: settle a round, and have a risky plan reviewed. Both can be repeated safely."""

import json
from collections.abc import Sequence
from dataclasses import asdict, dataclass

from astronous.common.errors import AdapterError
from astronous.quality.findings.advice import PLAN, Adviser, Question, other_provider, read_answer
from astronous.quality.findings.errors import FindingError
from astronous.quality.findings.history import Round
from astronous.quality.findings.ledger import Ledger
from astronous.quality.findings.model import INCONCLUSIVE, Opinion
from astronous.quality.findings.proof import digest
from astronous.quality.findings.selection import second_opinion_reason
from astronous.quality.findings.settings import Settings
from astronous.quality.findings.settle import Case, Tools, settle


@dataclass(frozen=True)
class PlanCase:
    """A plan before its build. `author` is the provider that wrote it; it never reviews its own plan."""

    request: str
    risk: str
    areas: tuple[str, ...]
    text: str
    author: str


def settle_round(case: Case, ledger: Ledger, settings: Settings, tools: Tools) -> Round:
    """Settle and store a round. The same facts return the stored answer, unless something was left unsettled."""
    commit = case.change.commit
    history = ledger.history(case.request, commit)
    reviews = sorted((review.role, review.provider, review.raw) for review in case.reviews)
    closed = sorted(history.closed_evidence())
    facts = digest(case.risk, case.requirement, asdict(case.change), reviews, closed, repr(settings))
    stored = ledger.stored(case.request, commit, facts)
    if stored and not _is_unsettled(stored):
        return stored
    outcome = settle(case, history, settings, tools)
    ledger.save(outcome, facts)
    document: Round = json.loads(json.dumps(outcome.to_dict()))
    return document


def review_plan(
    case: PlanCase, ledger: Ledger, settings: Settings, adviser: Adviser | None
) -> Opinion | None:
    """Ask another provider about a risky plan. None means the rule does not ask for it.

    The opinion has an empty verdict when nobody answered; then `provider` says whether one was asked.
    """
    if not case.text.strip():
        raise FindingError("the plan is empty")
    because = second_opinion_reason(settings, case.risk, case.areas, 0)
    if not because:
        return None
    plan = digest(case.text, case.risk, sorted(case.areas), case.author, repr(settings))
    stored = ledger.plan(case.request, plan)
    if stored and stored.verdict:
        return stored
    opinion = _ask_about_plan(case, because, other_provider(settings.advisers, {case.author}), adviser)
    ledger.save_plan(case.request, plan, opinion)
    return opinion


def _ask_about_plan(case: PlanCase, because: str, provider: str, adviser: Adviser | None) -> Opinion:
    if adviser is None or not provider:
        return Opinion(PLAN, because, "", "", "not asked: no other provider is configured; set advisers")
    subject = {"risk": case.risk, "areas": sorted(case.areas), "plan": case.text}
    try:
        answer = read_answer(adviser.ask(Question(PLAN, provider, "", case.request, subject)))
    except AdapterError as error:
        return Opinion(PLAN, because, provider, "", f"no valid answer: {error}")
    return Opinion(PLAN, because, provider, answer.verdict, answer.reason)


def _is_unsettled(stored: Round) -> bool:
    opinion = stored["second_opinion"]
    is_unanswered = bool(opinion and opinion["provider"] and not opinion["verdict"])
    items: Sequence[Round] = stored["items"]
    return is_unanswered or any(item["status"] == INCONCLUSIVE for item in items)
