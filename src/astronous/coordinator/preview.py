"""The job a role of a request would get now. Reads only: nothing is ordered, stored or reserved.

A job that is already ordered is returned as stored. For any other the specification is built as the ledger would
build it; how a worker writes the prompt of it is not known here.
"""

import json
import sqlite3
from typing import Any

from astronous.coordinator.active import Active
from astronous.coordinator.briefing import read_briefing
from astronous.coordinator.capacity import Fleet, all_limits
from astronous.coordinator.errors import RefusalError, not_found
from astronous.coordinator.ledger import factory_messages
from astronous.coordinator.memory import Memory
from astronous.coordinator.orders import find_session, read_base
from astronous.coordinator.placement import Offer, Offers
from astronous.coordinator.rows import REQUEST, SubjectRow, select_jobs, select_subjects
from astronous.coordinator.slices import PLANNER
from astronous.coordinator.snapshot import describe_task, read_fleet, read_recent
from astronous.coordinator.specs import Assignment, build_spec
from astronous.engine.actions import Action, ActionKind

_OPEN_JOB = (
    "SELECT key, spec, machine FROM jobs WHERE subject = ? AND kind = ? AND status IN ('queued', 'leased') "
    "AND json_extract(spec, '$.role') = ? AND ? IN ('', json_extract(spec, '$.provider')) "
    "ORDER BY created_at DESC LIMIT 1"
)


def read_preview(
    connection: sqlite3.Connection,
    active: Active,
    memory: Memory,
    now: float,
    request: str,
    role: str,
    provider: str,
) -> dict[str, Any]:
    """Return `job`, as `claim` would give it without a token, and the `machine` it would run on.

    Args:
        provider: Only this one; empty for the one the model policy takes.

    Raises:
        RefusalError: The request or the provider does not exist, or no job could be built for it yet.
    """
    subject = f"{REQUEST}/{request.removeprefix(f'{REQUEST}/')}"
    row = select_subjects(connection, [subject]).get(subject)
    if row is None:
        raise not_found(f"request {request}")
    found = connection.execute(_OPEN_JOB, (subject, str(ActionKind.START_AGENT), role, provider)).fetchone()
    if found:
        return _answer(found["key"], json.loads(found["spec"]), found["machine"])
    if provider and provider not in active.configuration.providers:
        raise not_found(f"provider {provider}")
    base = read_base(connection, row.project)
    if not base:
        raise RefusalError(409, "no_base", f"no machine reported the base commit of {row.project} yet")
    fleet = read_fleet(connection, active.configuration, now)
    action = _would_order(connection, active, memory, fleet, row, role, provider)
    session = find_session(connection, action, active.configuration.adapters)
    flow = active.flows[row.project]
    briefing = read_briefing(
        connection,
        action,
        row,
        goes_on=bool(session),
        restricted=bool(active.configuration.projects[row.project].accounts),
    )
    if messages := factory_messages(connection, active.configuration, flow, action, row):
        briefing["messages"] = messages
    project = active.configuration.projects[row.project]
    assignment = Assignment(action, row, project, flow, base, session, briefing)
    offer = action.arguments["offer"]
    assert isinstance(offer, dict)
    return _answer(action.key, build_spec(active.configuration, assignment), str(offer["machine"]))


def _answer(key: str, spec: dict[str, Any], machine: str) -> dict[str, Any]:
    return {"job": {"key": key, "token": "", "spec": spec}, "machine": machine}


def _would_order(
    connection: sqlite3.Connection,
    active: Active,
    memory: Memory,
    fleet: Fleet,
    row: SubjectRow,
    role: str,
    provider: str,
) -> Action:
    job, item = (role, "") if role in ("builder", PLANNER) else ("reviewer", role)
    jobs = select_jobs(connection, [row.id])[row.id]
    limits = {name: limit.value for name, limit in all_limits(fleet).items()}
    recent = read_recent(connection, fleet.now, active.policy.cache_ttl_minutes)
    offers = Offers(fleet, limits, active.policy, recent).for_agent(
        describe_task(row, job, jobs), memory.pools.used()
    )
    listed = offers.value if isinstance(offers.value, list) else []
    offer = next(
        (found for found in listed if isinstance(found, dict) and provider in ("", found["provider"])),
        None,
    ) or _any_offer(active, row.project, provider)
    slot = ":".join(filter(None, (str(ActionKind.START_AGENT), job, item)))
    return Action(
        f"{row.id}/{slot}/e{row.entry}/preview/a1",
        ActionKind.START_AGENT,
        row.id,
        "preview",
        arguments={"job": job, "item": item, "offer": offer, "uses": offer["uses"]},
    )


def _any_offer(active: Active, project: str, provider: str) -> Offer:
    """Name an account although none takes work now: the prompt does not depend on whether there is room."""
    configuration = active.configuration
    allowed = configuration.projects[project].accounts or tuple(configuration.accounts)
    for account in configuration.accounts.values():
        if (
            account.name in allowed
            and account.enabled
            and account.machines
            and provider in ("", account.provider)
        ):
            return {
                "machine": account.machines[0],
                "account": account.name,
                "provider": account.provider,
                "model": configuration.providers[account.provider].models[0],
                "effort": "",
                "uses": {},
            }
    raise RefusalError(409, "no_account", f"no enabled account {f'of {provider} ' if provider else ''}exists")
