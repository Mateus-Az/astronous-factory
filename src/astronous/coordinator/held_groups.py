"""Groups of requests whose batch failed without a culprit: they wait for another base, or for a person to try again."""

import sqlite3
from collections.abc import Iterable, Mapping

from astronous.coordinator.rows import SubjectRow, select_facts, select_subjects, store_fact
from astronous.coordinator.store import Change
from astronous.engine.actions import Action
from astronous.engine.facts import Fact

_ISOLATION = "isolation.result"
_GROUP = "batch.group"
"""Fact of a request: the group it was in when a batch ended without a culprit."""


def hold_group(change: Change, batch: SubjectRow, action: Action) -> None:
    """Keep the same branches on the same base from forming the batch that just ended without a culprit."""
    group, base, project = batch.record.get("group", ""), str(batch.record.get("base", "")), batch.project
    found = action.arguments.get("facts")
    isolation = found.get(_ISOLATION) if isinstance(found, Mapping) else None
    is_base = isinstance(isolation, Mapping) and isolation["value"] == "base_broken"
    why = (
        f"the base {base[:12]} fails without any member" if is_base else f"{batch.id} ended without a culprit"
    )
    output = str(isolation["reason"]).partition("\n")[2] if is_base and isinstance(isolation, Mapping) else ""
    reason = f"{why}; it starts again when the base moves or with `astronous resume project {project}`"
    reason = f"{reason}\n{output}".strip()
    key = f"repository/{project}/group.{group}"
    earlier = select_facts(change.connection, [key]).get(key)
    again = earlier.basis if earlier else ""
    store_fact(change.connection, key, Fact(base, observed_at=change.now, basis=again, reason=reason))
    for name, row in select_subjects(change.connection, [member["id"] for member in batch.members]).items():
        held = Fact(group, observed_at=change.now, basis=f"e{row.entry}")
        store_fact(change.connection, f"{name}/{_GROUP}", held)
    if is_base:
        broken = Fact(reason, observed_at=change.now, basis=f"{base[:12]}{again}")
        if store_fact(change.connection, f"repository/{project}/base.broken", broken):
            change.facts.add(f"repository/{project}/base.broken")


def release_groups(change: Change, project: str) -> int:
    """Let every group of a project that waits for another base try this one again; return how many did."""
    prefix = f"repository/{project}/group."
    rows = change.connection.execute(
        "SELECT key FROM facts WHERE substr(key, 1, ?) = ?", (len(prefix), prefix)
    )
    held = {
        key: fact
        for key, fact in select_facts(change.connection, [row["key"] for row in rows]).items()
        if fact.value
    }
    for key in held:
        # The moment makes it another episode, or the engine would say that this batch was already created.
        store_fact(change.connection, key, Fact("", observed_at=change.now, basis=f"{change.now:.0f}"))
    change.facts.add(f"repository/{project}/batch_plan.ready")
    return len(held)


def held_reasons(connection: sqlite3.Connection, rows: Iterable[SubjectRow]) -> dict[str, str]:
    """Return why requests that are in no batch get none, when their group waits for another base."""
    rows = [row for row in rows if not row.batch]
    groups = select_facts(connection, [f"{row.id}/{_GROUP}" for row in rows])
    wanted = {
        row.id: (f"repository/{row.project}/group.{group.value}", f"project/{row.project}/base.commit")
        for row in rows
        if (group := groups.get(f"{row.id}/{_GROUP}")) and group.basis == f"e{row.entry}"
    }
    facts = select_facts(connection, sorted({key for keys in wanted.values() for key in keys}))
    return {
        name: f"held: {facts[group].reason}"
        for name, (group, base) in wanted.items()
        if group in facts and base in facts and facts[group].value == facts[base].value
    }
