"""Builds the text of a message from a delivery. Everything that reaches a channel passes through `scrub`."""

import json

from astronous.observability.notices.model import Delivery, Item, Message
from astronous.observability.notices.safe_text import hide_secrets, scrub


def render(delivery: Delivery, now: float, max_chars: int) -> Message:
    count = len(delivery.items) + delivery.more
    noun = "thing waits" if count == 1 else "things wait"
    title = f"{count} {noun} for you" + (" (urgent)" if delivery.urgent else "")
    lines = [_line(item, now, max_chars) for item in delivery.items]
    if delivery.more:
        lines.append(f"and {delivery.more} more")
    return Message(delivery.person, title, hide_secrets("\n".join(lines)), delivery.urgent)


def to_json(message: Message) -> bytes:
    record = {
        "person": message.person,
        "title": message.title,
        "body": message.body,
        "urgent": message.urgent,
    }
    return json.dumps(record, sort_keys=True).encode("utf-8")


def _line(item: Item, now: float, max_chars: int) -> str:
    waiting = _age(now - item.since)
    project = scrub(item.project, 40)
    summary = scrub(item.summary, max_chars) or "(no summary)"
    escalated = f" [first told {scrub(item.escalated_from, 40)}]" if item.escalated_from else ""
    return f"- {project}: {summary} ({item.reason}, waiting {waiting}){escalated}"


def _age(seconds: float) -> str:
    seconds = max(seconds, 0.0)
    if seconds < 90:
        return "under 2 minutes"
    if seconds < 5400:
        return f"{round(seconds / 60)} minutes"
    if seconds < 172800:
        return f"{round(seconds / 3600)} hours"
    return f"{round(seconds / 86400)} days"
