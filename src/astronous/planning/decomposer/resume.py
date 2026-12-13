"""Drafts a follow-up request from the "Remaining" section of a delivery report. Writes nothing."""

import re
from collections.abc import Collection
from typing import Any

from astronous.common.errors import AstronousError
from astronous.planning.decomposer.model import QueueTask
from astronous.planning.decomposer.settings import Settings

_SECTION = re.compile(r"^## Remaining[ \t]*\r?\n(.*?)(?=^## |\Z)", re.DOTALL | re.MULTILINE)
_BULLET = re.compile(r"^(?:[-*]|\d+[.)]) ", re.MULTILINE)
_NOTHING = re.compile(r"(?:nothing|none)(?: (?:left|remaining|to do))?[.!]?", re.IGNORECASE)
_TITLE_LIMIT = 80


class ContinuationError(AstronousError):
    """There is nothing to continue: the task is unknown or the report lists no work left."""


def draft_continuation(
    task: QueueTask, report: str, queue_ids: Collection[str], settings: Settings
) -> dict[str, Any]:
    """Return a request with one slice per remaining item that is work, not a gap in proof.

    The draft has no criteria and no estimate on purpose: it is refused until its author completes it.

    Raises:
        ContinuationError: The report has no remaining work.
    """
    items = _remaining_items(report, settings)
    if not items:
        raise ContinuationError(f"the report of {task.id} lists no remaining work")
    slices: list[dict[str, Any]] = []
    number = 0
    for item in items:
        number = _next_free_number(task.id, number, queue_ids)
        slices.append(
            {
                "key": f"r{len(slices) + 1}",
                "id": f"{task.id}-c{number}",
                "title": item.split(". ")[0][:_TITLE_LIMIT],
                "text": item,
                "areas": list(task.areas),
                "after": [task.id],
                "continues_from": task.id,
                "risk": task.risk,
                "surfaces": list(task.surfaces),
                "criteria": [],
                "estimate_minutes": None,
            }
        )
    return {"request": f"Continuation of {task.id}: what the delivery left undone", "slices": slices}


def _remaining_items(report: str, settings: Settings) -> list[str]:
    section = _SECTION.search(report)
    if not section:
        return []
    body = section.group(1)
    raw_items = _BULLET.split(body)[1:] or [body]  # a single paragraph counts as one item
    items = [re.sub(r"\s+", " ", item).strip() for item in raw_items]
    return [
        item
        for item in items
        if item and not settings.unverified.search(item) and not _NOTHING.fullmatch(item)
    ]


def _next_free_number(task_id: str, last: int, queue_ids: Collection[str]) -> int:
    number = last + 1
    while f"{task_id}-c{number}" in queue_ids:
        number += 1
    return number
