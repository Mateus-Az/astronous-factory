"""Decides one event: judges it with every rule, ranks the violations, applies observe mode.

Pure: no clock, no environment and no files are read here. The resolver is the only door to the file system.
"""

from __future__ import annotations

import os

from astronous.safety.guard import checks, winpaths
from astronous.safety.guard.analyzer import analyze
from astronous.safety.guard.context import (
    Budget,
    Context,
    Resolver,
    Walk,
    build_homes,
    build_roots,
    candidates,
)
from astronous.safety.guard.model import (
    ACTION_COMMAND,
    ACTION_READ,
    ACTION_SEARCH,
    ACTION_WRITE,
    PRECEDENCE,
    RULE_ROLE,
    Decision,
    Event,
    Violation,
)
from astronous.safety.guard.policy import Policy

NESTED_CHARACTERS = 300_000
"""How much text inside nested shells and substitutions is judged for one event; the line itself is always judged."""


def evaluate(event: Event, policy: Policy, resolve_real: Resolver = os.path.realpath) -> Decision:
    """Return allow or deny for `event`. The first violation in rule precedence is the one reported.

    An empty `event.environment` means no variables are known, so `$VAR` and `~` stay unjudged.
    """
    environment = dict(event.environment or {})
    if event.current_dir:
        environment["PWD"] = winpaths.normalize(event.current_dir)
    # Windows calls it otherwise, and Git Bash and PowerShell give every command a `HOME` all the same.
    home = environment.get("HOME") or environment.get("USERPROFILE", "")
    if home:
        environment["HOME"] = home
    context = Context(
        policy=policy,
        scope=event.scope,
        current_branch=event.current_branch,
        roots=build_roots(event.scope, home, resolve_real),
        homes=build_homes(environment, resolve_real),
        resolve_real=resolve_real,
    )
    walk = Walk(
        cwd=winpaths.normalize(event.current_dir) if event.current_dir else None,
        environment=environment,
        violations=[],
        budget=Budget(len(event.command) + NESTED_CHARACTERS),
    )
    _judge_role(event, context, walk)
    _judge_action(event, context, walk)
    return _decide(walk.violations, policy)


def _judge_role(event: Event, context: Context, walk: Walk) -> None:
    if event.role in context.policy.read_only_roles and event.action in (ACTION_COMMAND, ACTION_WRITE):
        walk.violations.append(
            context.violation(
                RULE_ROLE,
                event.action,
                f"the {event.role} role only reads; it cannot run or write ({event.action})",
            )
        )


def _judge_action(event: Event, context: Context, walk: Walk) -> None:
    if event.action == ACTION_COMMAND:
        analyze(event.command, context, walk)
    elif event.action in (ACTION_READ, ACTION_SEARCH):
        _judge_read(event.path, context, walk)
    elif event.action == ACTION_WRITE:
        _judge_read(event.path, context, walk)
        violation = checks.write_violation(event.path, context, walk)
        if violation:
            walk.violations.append(violation)


def _judge_read(path: str, context: Context, walk: Walk) -> None:
    """Check the name as written and where a link leads, so a link named `notes` to a credential is caught."""
    forms = [path, *candidates(path, walk.cwd, context.resolve_real)[1:]]
    for form in forms:
        violation = checks.credential_violation(form, context, walk.cwd)
        if violation:
            walk.violations.append(violation)


def _decide(violations: list[Violation], policy: Policy) -> Decision:
    ranked = sorted(violations, key=lambda item: PRECEDENCE.index(item.rule))
    observed = tuple(item for item in ranked if item.rule in policy.observe_rules)
    blocking = [item for item in ranked if item.rule not in policy.observe_rules]
    if blocking:
        return Decision(allowed=False, violation=blocking[0], observed=observed)
    return Decision(allowed=True, observed=observed)
