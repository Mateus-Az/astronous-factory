"""Turns facts into prioritized text items and the omission list. Pure: same facts, same items."""

import re
import time
from collections.abc import Iterable

from astronous.planning.context_pack.model import (
    Delivery,
    Facts,
    Item,
    Lesson,
    Message,
    Omission,
    WorkspaceState,
)
from astronous.planning.context_pack.select import RelatedNeighbor
from astronous.planning.context_pack.settings import Settings
from astronous.planning.context_pack.text import cut_text, fold, hide_secrets

GOAL, MESSAGES, NEIGHBORS, LESSONS, STATE = range(5)
SECTION_TITLES = (
    "Goal",
    "Active messages",
    "Neighbors and coordination",
    "Applicable lessons",
    "State and resume",
)
_LISTED_FILES = 60
_LISTED_SHARED_FILES = 15
_NEIGHBOR_REQUEST_CHARS = 700
_ATTEMPT_REASON_CHARS = 160
_BLOCKED_TAIL_CHARS = 300
_SECTION_HEADING = re.compile(r"(?ms)^## +(.+?)\n(.*?)(?=^## |\Z)")


def build_items(
    facts: Facts,
    mode: str,
    messages: Iterable[Message],
    lessons: Iterable[Lesson],
    related: Iterable[RelatedNeighbor],
    settings: Settings,
) -> tuple[list[Item], list[Omission]]:
    """Return the items in section order, and what was left out before any budget applied."""
    items = [_goal(facts, mode)]
    items += [_message(message, settings) for message in messages]
    items += _neighbor_items(facts, related, settings)
    items += [_lesson(lesson) for lesson in lessons]
    items += _state_items(facts, mode)
    return [item for item in items if item.text.strip()], _omissions(facts)


def _goal(facts: Facts, mode: str) -> Item:
    task, state = facts.task, facts.state
    lines = [
        f"id {task.id} · mode {mode} · workspace {facts.workspace}"
        + (f" · branch {task.branch}" if task.branch else ""),
        f"base {(state.base_sha if state else '')[:12] or '?'} · risk {task.risk or '?'} · surfaces {', '.join(task.surfaces) or '?'}",
        f"areas: {', '.join(task.areas) or '-'}",
        "",
        f"# {task.title or task.id}",
        task.text.strip(),
    ]
    unsaid = [criterion for criterion in task.criteria if criterion not in task.text]
    if unsaid:
        lines += ["", "Acceptance criteria:", *(f"- {criterion}" for criterion in unsaid)]
    lines += [
        f"Shared rules (read in full): {rule.path} · digest {rule.digest} · {_utc(rule.modified_at)}"
        for rule in facts.rules
    ]
    lines += ["", 'Do not reread what is embedded below; what was left out is listed under "Omitted items".']
    return Item(GOAL, None, "\n".join(lines))


def _message(message: Message, settings: Settings) -> Item:
    source = None if message.sender in settings.trusted_senders else f"message from {message.sender}"
    return Item(
        MESSAGES,
        f"message {message.id} ({message.priority}) from {message.sender}",
        message.text,
        source=source,
    )


def _neighbor_items(facts: Facts, related: Iterable[RelatedNeighbor], settings: Settings) -> list[Item]:
    items = []
    for neighbor in related:
        shared = ", ".join(neighbor.shared_files[:_LISTED_SHARED_FILES]) or "-"
        more = " …" if len(neighbor.shared_files) > _LISTED_SHARED_FILES else ""
        lines = [f"shared areas: {', '.join(neighbor.shared_areas) or '-'}", f"shared files: {shared}{more}"]
        if neighbor.requests:
            lines.append(
                f"Their {settings.requests_file}:\n{hide_secrets(neighbor.requests)[:_NEIGHBOR_REQUEST_CHARS]}"
            )
        items.append(
            Item(NEIGHBORS, f"neighbor {neighbor.id}", "\n".join(lines), source=f"task {neighbor.id}")
        )
    for file_name, text in (
        (settings.requests_file, facts.own_requests),
        (settings.contract_file, facts.own_contract),
    ):
        items.append(Item(NEIGHBORS, file_name, text, "tail", f"{file_name} of this task"))
    items += [_delivery(delivery, settings) for delivery in facts.deliveries if delivery.text]
    return items


def _delivery(delivery: Delivery, settings: Settings) -> Item:
    excerpt = _excerpt(delivery.text or "", settings.delivery_sections, settings.delivery_excerpt_bytes)
    name = f"predecessor {delivery.task_id} (excerpt; full file at {delivery.path})"
    return Item(NEIGHBORS, name, excerpt, source=f"delivery of {delivery.task_id}")


def _excerpt(text: str, wanted: Iterable[str], limit: int) -> str:
    """The sections of a delivery whose title starts with a wanted word, each cut to `limit` bytes."""
    titles = [fold(title) for title in wanted]
    parts = [
        f"## {match[1]}\n{cut_text(hide_secrets(match[2].strip()), limit)}"
        for match in _SECTION_HEADING.finditer(text)
        if any(fold(match[1]).startswith(title) for title in titles)
    ]
    return "\n".join(parts)


def _lesson(lesson: Lesson) -> Item:
    files = f" · files: {', '.join(lesson.files)}" if lesson.files else ""
    return Item(LESSONS, None, f"- [{lesson.id}] ({lesson.level}) {lesson.rule}{files}")


def _state_items(facts: Facts, mode: str) -> list[Item]:
    items = [_workspace_item(facts.state)] if facts.state and facts.state.touched else []
    if mode != "build":
        items.append(
            Item(
                STATE,
                "findings from earlier reviews",
                "\n".join(facts.findings[:20]),
                source="earlier review",
            )
        )
        items.append(Item(STATE, "last gate report", facts.gate_report, "tail", "gate report"))
    items += [
        Item(STATE, f"log {log.name} (exit {log.exit_code})", log.text, "tail", f"log {log.name}")
        for log in facts.logs
    ]
    if mode == "build":
        # Later the changed files say where the work is.
        names = "\n".join(facts.area_files)
        items.append(Item(STATE, "files in these areas", names, source="the repository"))
    if mode == "resume":
        items.append(Item(STATE, "earlier attempts", _attempt_lines(facts), source="attempt record"))
    items.append(Item(STATE, "notes (tail)", facts.notes, "tail", "notes of this task"))
    items += [
        Item(STATE, f"file {target.name}", target.text or "", source=f"file {target.name}")
        for target in facts.targets
    ]
    return items


def _workspace_item(state: WorkspaceState) -> Item:
    shown = state.touched[:_LISTED_FILES]
    more = f"\n[+{len(state.touched) - _LISTED_FILES} files]" if len(state.touched) > _LISTED_FILES else ""
    head = (
        f"last commit: {state.last_commit}\nchanges against {state.base_ref or 'HEAD'} and the working tree:"
    )
    return Item(STATE, "git", "\n".join([head, *shown]) + more + f"\n{state.diff_summary}")


def _attempt_lines(facts: Facts) -> str:
    lines = [
        f"- {a.time} {a.provider}: {a.outcome} {hide_secrets(a.reason)[-_ATTEMPT_REASON_CHARS:]}".rstrip()
        for a in facts.task.attempts
    ]
    if facts.blocked.strip():
        lines.append(f"- blocked note: …{hide_secrets(facts.blocked.strip())[-_BLOCKED_TAIL_CHARS:]}")
    return "\n".join(lines)


def _omissions(facts: Facts) -> list[Omission]:
    denied = [Omission(name, 0, 0, "denied_path") for name in (facts.state.denied if facts.state else ())]
    targets = [Omission(t.name, 0, 0, t.problem) for t in facts.targets if t.problem]
    return denied + targets


def _utc(timestamp: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.gmtime(timestamp))
