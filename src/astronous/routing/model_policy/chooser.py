"""Picks provider, account, model and effort for one task.

Order of authority, never changed by the data: owner rules, then measured history, then the default
matrix; after that a retry climbs one step, a known diff size moves the reviewer, and last the
availability of accounts decides between running, switching provider and waiting. Pure: history,
availability and the request come in, a decision goes out. It reads no files, clock or environment.
"""

import hashlib
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from typing import Any

from astronous.common.errors import ConfigError
from astronous.routing.model_policy.availability import Availability, Pick, Want, is_usable, pick_account
from astronous.routing.model_policy.history import GroupStats, Outcome, group_outcomes
from astronous.routing.model_policy.policy import ANY_ROLE, Choice, Policy
from astronous.routing.model_policy.rules import Constraints, Limit, resolve_constraints

RUN = "run"
WAIT = "wait"
MAX_DISCARDED = 6


@dataclass(frozen=True)
class DiffSummary:
    lines: int
    files: int
    critical: bool = False


@dataclass(frozen=True)
class Request:
    """`attempt` is 1 for the first run and 2 or more for rework; `risk` defaults to the policy's.

    `account` is the one the task already ran on, if any; `project` lets a warm prompt cache count.
    """

    kind: str
    role: str
    risk: str | None = None
    task_id: str | None = None
    attempt: int = 1
    owner_requested: bool = False
    diff: DiffSummary | None = None
    project: str | None = None
    account: str | None = None


@dataclass(frozen=True)
class Discarded:
    """A measured setting that was left out, and why."""

    choice: Choice
    reason: str


@dataclass(frozen=True)
class Decision:
    """`origin` names the step that settled the choice: rule, history, default, exploration,
    escalation, post-diff or fallback. A `wait` decision carries what would have run.

    `providers` are those the owner listed for this work, in the order they are tried; `limit` is set
    when a rule says who may take over after them."""

    action: str
    kind: str
    role: str
    risk: str
    attempt: int
    task_id: str | None
    provider: str
    account: str | None
    model: str
    effort: str
    origin: str
    rules: tuple[str, ...]
    reason: str
    basis: GroupStats | None
    discarded: tuple[Discarded, ...]
    fallback: bool
    providers: tuple[str, ...] = ()
    limit: Limit | None = None

    def as_dict(self) -> dict[str, Any]:
        """Return a JSON-ready form; rates are rounded for reading."""
        rounded: dict[str, Any] = _rounded(asdict(self))
        for name in ("providers", "limit"):
            if not rounded[name]:
                del rounded[name]
        return rounded


@dataclass(frozen=True)
class _Plan:
    choice: Choice
    origin: str
    notes: tuple[str, ...]
    basis: GroupStats | None
    discarded: tuple[Discarded, ...]
    providers: tuple[str, ...] = ()


@dataclass(frozen=True)
class _Context:
    request: Request
    policy: Policy
    risk: str
    constraints: Constraints
    availability: Availability
    groups: tuple[GroupStats, ...]


def choose(
    request: Request, policy: Policy, history: Sequence[Outcome], availability: Availability | None = None
) -> Decision:
    """Decide how to run `request`.

    Raises:
        ConfigError: The risk or attempt is invalid, the rules contradict each other, or every model is forbidden.
    """
    if request.attempt < 1:
        raise ConfigError(f"attempt must be 1 or more, got {request.attempt}")
    risk = request.risk or policy.default_risk
    if risk not in policy.risk_levels:
        raise ConfigError(f"unknown risk {risk!r}; use one of {', '.join(policy.risk_levels)}")
    facts = {"kind": request.kind, "role": request.role, "risk": risk}
    constraints = resolve_constraints(policy, facts, request.owner_requested)
    relevant = [o for o in history if o.kind == request.kind and o.role == request.role]
    groups = tuple(
        stats
        for stats in group_outcomes(relevant)
        if constraints.allows(Choice(stats.provider, stats.model, stats.effort))
    )
    context = _Context(request, policy, risk, constraints, availability or {}, groups)
    plan = _initial_plan(context)
    for step in (_explore, _escalate, _adjust_to_diff):
        plan = step(context, plan)
    return _settle(context, plan)


def _initial_plan(context: _Context) -> _Plan:
    eligible: list[GroupStats] = []
    discarded: list[Discarded] = []
    for stats in context.groups:
        reason = _why_not_eligible(context, stats)
        if reason is None:
            eligible.append(stats)
        else:
            discarded.append(Discarded(Choice(stats.provider, stats.model, stats.effort), reason))
    shown = tuple(discarded[:MAX_DISCARDED])
    if not eligible:
        return _default_plan(context, shown)
    eligible = _on_own_provider(context, eligible)
    best = min(eligible, key=_cost_order(context, eligible))
    cost = "tokens" if _all_have_tokens(eligible) else "minutes"
    reason = f"lowest median {cost} among {len(eligible)} setting(s) that pass first try"
    choice = Choice(best.provider, best.model, best.effort)
    return _Plan(choice, "history", (reason,), best, shown, context.constraints.providers)


def _on_own_provider(context: _Context, eligible: list[GroupStats]) -> list[GroupStats]:
    """Keep the task on the provider of its account while that account has quota and a measured setting exists."""
    name = context.request.account
    owners = sorted(
        provider
        for provider, accounts in context.availability.items()
        if any(account.name == name and account.available for account in accounts)
    )
    own = [stats for stats in eligible if stats.provider in owners]
    return own or eligible


def _quality_floor(context: _Context) -> float:
    policy = context.policy
    return policy.strict_quality_floor if context.risk == policy.strict_risk else policy.quality_floor


def _why_not_eligible(context: _Context, stats: GroupStats) -> str | None:
    policy = context.policy
    floor = _quality_floor(context)
    named = context.constraints.providers
    if named and stats.provider not in named:
        return "provider is not named by the owner rule"
    if stats.samples < policy.min_samples:
        return f"{stats.samples} of {policy.min_samples} samples needed"
    if stats.first_try_rate < floor:
        return f"first-try rate {stats.first_try_rate:.2f} below {floor:.2f}"
    if not is_usable(stats.provider, context.availability):
        return "provider has no usable account"
    return None


def _cost_order(context: _Context, eligible: Sequence[GroupStats]) -> Callable[[GroupStats], tuple[Any, ...]]:
    use_tokens = _all_have_tokens(eligible)

    def order(stats: GroupStats) -> tuple[Any, ...]:
        cost = stats.tokens_p50 if use_tokens else stats.minutes_p50
        rank = context.policy.provider_rank(stats.provider)
        return (
            _last_if_missing(cost),
            _last_if_missing(stats.minutes_p50),
            -stats.first_try_rate,
            rank,
            stats.model,
            stats.effort,
        )

    return order


def _all_have_tokens(stats: Sequence[GroupStats]) -> bool:
    return all(item.tokens_p50 is not None for item in stats)


def _last_if_missing(value: float | None) -> float:
    return math.inf if value is None else value


def _default_plan(context: _Context, discarded: tuple[Discarded, ...]) -> _Plan:
    matrix = context.policy.defaults
    role = context.request.role if context.request.role in matrix else ANY_ROLE
    cell = matrix[role][context.risk]
    forced, named = context.constraints.forced, context.constraints.providers
    origin, reason = (
        ("rule", "owner rule fixes the choice")
        if forced or named
        else ("default", "no measured setting qualifies")
    )
    if not named and "provider" not in forced:
        named = context.policy.cell_providers.get((role, context.risk), ())
    if named:
        cell = replace(cell, provider=named[0])
    choice = replace(cell, **forced)
    return _Plan(_avoid_vetoed_model(context, choice), origin, (reason,), None, discarded, named)


def _avoid_vetoed_model(context: _Context, choice: Choice) -> Choice:
    constraints = context.constraints
    if not constraints.is_vetoed(choice.model):
        return choice
    for model in context.policy.model_ladder:
        if not constraints.is_vetoed(model):
            return replace(choice, model=model)
    raise ConfigError(
        "every model on the ladder is forbidden for this request; change the rules or the ladder"
    )


def _explore(context: _Context, plan: _Plan) -> _Plan:
    every, task_id, efforts = (
        context.policy.exploration_every,
        context.request.task_id,
        context.policy.efforts,
    )
    if task_id is None or not _may_explore(context, plan) or _bucket(task_id, every) != 0:
        return plan
    lower = efforts[efforts.index(plan.choice.effort) - 1]
    note = f"exploration: one step lower, 1 task in {every}, so the history can compare efforts"
    return replace(
        plan, choice=replace(plan.choice, effort=lower), origin="exploration", notes=(*plan.notes, note)
    )


def _may_explore(context: _Context, plan: _Plan) -> bool:
    efforts = context.policy.efforts
    return (
        context.policy.exploration_every > 0
        and plan.origin == "history"
        and context.request.attempt == 1
        and context.risk != context.policy.strict_risk
        and "effort" not in context.constraints.forced
        and plan.choice.effort in efforts[1:]
    )


def _bucket(task_id: str, every: int) -> int:
    digest = hashlib.sha256(task_id.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") % every


def _escalate(context: _Context, plan: _Plan) -> _Plan:
    """Climb one step for every `escalate_after` attempts that failed: the effort first, then the model."""
    for _ in range((context.request.attempt - 1) // context.policy.escalate_after):
        higher = _step_higher(context, plan)
        if higher is plan:
            break
        plan = higher
    return plan


def _step_higher(context: _Context, plan: _Plan) -> _Plan:
    policy, forced = context.policy, context.constraints.forced
    effort = None if "effort" in forced else _step_up(plan.choice.effort, policy.effort_ladder)
    if effort:
        return _climbed(
            plan, replace(plan.choice, effort=effort), f"attempt {context.request.attempt}: effort up"
        )
    model = None if "model" in forced else _step_up(plan.choice.model, policy.model_ladder)
    if model and not context.constraints.is_vetoed(model):
        return _climbed(
            plan, replace(plan.choice, model=model), f"attempt {context.request.attempt}: model up"
        )
    return plan


def _climbed(plan: _Plan, choice: Choice, note: str) -> _Plan:
    return replace(plan, choice=choice, origin="escalation", notes=(*plan.notes, note))


def _step_up(current: str, ladder: Sequence[str]) -> str | None:
    if current in ladder and ladder.index(current) < len(ladder) - 1:
        return ladder[ladder.index(current) + 1]
    return None


def _adjust_to_diff(context: _Context, plan: _Plan) -> _Plan:
    review, diff = context.policy.diff_review, context.request.diff
    if review is None or diff is None or context.request.role != review.role:
        return plan
    if "model" in context.constraints.forced:
        return plan
    ladder = context.policy.model_ladder
    small = (
        context.request.attempt == 1
        and context.risk != context.policy.strict_risk
        and diff.lines <= review.small_lines
        and diff.files <= review.small_files
    )
    if diff.critical or diff.lines >= review.large_lines:
        target = ladder[-1]
    elif small:
        target = ladder[0]
    else:
        return plan
    if target == plan.choice.model or context.constraints.is_vetoed(target):
        return plan
    note = (
        f"diff of {diff.lines} lines in {diff.files} files, critical={diff.critical}: reviewer model {target}"
    )
    return replace(
        plan, choice=replace(plan.choice, model=target), origin="post-diff", notes=(*plan.notes, note)
    )


def _settle(context: _Context, plan: _Plan) -> Decision:
    provider = plan.choice.provider
    if plan.providers:
        plan = replace(plan, providers=_in_turn(context, plan))
    for name in plan.providers or (provider,):
        if is_usable(name, context.availability):
            return _run(context, plan if name == provider else _moved(plan, name), name)
    alternative = None if context.constraints.blocks_fallback else _alternative(context)
    if alternative is None:
        note = f"{provider} has no usable account and no alternative is allowed"
        if limit := context.constraints.limit:
            note = f"{note} by rule {', '.join(limit.rules)}"
        return _decision(context, replace(plan, notes=(*plan.notes, note)), WAIT, None)
    choice = Choice(alternative.provider, alternative.model, alternative.effort)
    note = f"{provider} has no usable account: switched to measured {alternative.provider}"
    switched = replace(plan, choice=choice, origin="fallback", notes=(*plan.notes, note), basis=alternative)
    return _run(context, switched, choice.provider)


def _in_turn(context: _Context, plan: _Plan) -> tuple[str, ...]:
    """Order the listed providers: the one of the task's own account, then the planned one, then the rest."""

    def is_not_own(provider: str) -> bool:
        accounts = context.availability.get(provider, ())
        return not any(item.name == context.request.account and item.available for item in accounts)

    return tuple(sorted(dict.fromkeys((plan.choice.provider, *plan.providers)), key=is_not_own))


def _moved(plan: _Plan, provider: str) -> _Plan:
    note = f"listed providers: {provider} takes the place of {plan.choice.provider}"
    choice = replace(plan.choice, provider=provider)
    return replace(plan, choice=choice, notes=(*plan.notes, note), basis=None)


def _run(context: _Context, plan: _Plan, provider: str) -> Decision:
    request = context.request
    want = Want(request.project, request.role, request.account)
    pick: Pick = pick_account(provider, context.availability, context.policy, want)
    notes = (*plan.notes, pick.note) if pick.note else plan.notes
    return _decision(context, replace(plan, notes=notes), RUN, pick.account)


def _alternative(context: _Context) -> GroupStats | None:
    floor = _quality_floor(context)
    usable = [
        stats
        for stats in context.groups
        if stats.first_try_rate >= floor and is_usable(stats.provider, context.availability)
    ]
    if (limit := context.constraints.limit) and limit.fallback:
        order = limit.fallback
        usable = [stats for stats in usable if stats.provider in order]
        return min(
            _on_own_provider(context, usable),
            key=lambda s: (order.index(s.provider), -s.first_try_rate, s.model, s.effort),
            default=None,
        )
    rank = context.policy.provider_rank
    return min(
        _on_own_provider(context, usable),
        key=lambda s: (-s.first_try_rate, rank(s.provider), s.model, s.effort),
        default=None,
    )


def _decision(context: _Context, plan: _Plan, action: str, account: str | None) -> Decision:
    request = context.request
    return Decision(
        action=action,
        kind=request.kind,
        role=request.role,
        risk=context.risk,
        attempt=request.attempt,
        task_id=request.task_id,
        provider=plan.choice.provider,
        account=account,
        model=plan.choice.model,
        effort=plan.choice.effort,
        origin=plan.origin,
        rules=context.constraints.rule_ids,
        reason="; ".join(plan.notes),
        basis=plan.basis,
        discarded=plan.discarded,
        fallback=plan.origin == "fallback",
        providers=plan.providers,
        limit=context.constraints.limit,
    )


def _rounded(value: Any) -> Any:
    if isinstance(value, float):
        return round(value, 2)
    if isinstance(value, Mapping):
        return {key: _rounded(item) for key, item in value.items()}
    if isinstance(value, tuple | list):
        return [_rounded(item) for item in value]
    return value
