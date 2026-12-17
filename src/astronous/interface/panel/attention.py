"""What a person should look at, in order: what waits for them, what is stuck and why, what runs. Pure."""

from collections.abc import Mapping, Sequence
from typing import Any

from astronous.interface.panel.activity import Activity
from astronous.interface.panel.index import Item, RequestIndex
from astronous.interface.panel.settings import PanelSettings

MAX_LISTED = 50
MAX_QUESTIONS = 200


def describe_now(
    status: Mapping[str, Any],
    questions: Sequence[Mapping[str, Any]],
    index: RequestIndex,
    activity: Activity,
    settings: PanelSettings,
) -> dict[str, Any]:
    now = float(status.get("now") or 0)
    asked = {question.get("subject") for question in questions}
    queue = settings.path[:1]
    working = [
        item
        for item in index.open_items()
        if item.get("stage") not in settings.waits_for_person
        and item.get("stage") not in queue
        and item.get("stage") not in settings.parked
        and f"request/{item['id']}" not in asked
    ]
    stuck = [item for item in working if now - float(item.get("since") or 0) >= settings.stuck_after]
    running = working[len(stuck) :]
    return {
        "now": now,
        "questions": list(questions[:MAX_QUESTIONS]),
        "questions_total": len(questions),
        "stuck": [_explain(item, activity) for item in stuck[:MAX_LISTED]],
        "stuck_total": len(stuck),
        "running": [_explain(item, activity) for item in running[: -MAX_LISTED - 1 : -1]],
        "running_total": len(running),
        "obstacles": list_obstacles(status),
        "stages": index.count_stages(),
        "agents": status.get("agents") or {},
        "moves": activity.recent_moves(20),
    }


def list_obstacles(status: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Name the machines and accounts that cannot take work now."""
    machines = [
        {"kind": "machine", "id": item.get("id"), "state": item.get("state"), "reason": item.get("reason")}
        for item in status.get("machines") or []
        if item.get("state") != "active" or item.get("reason")
    ]
    accounts = [
        {
            "kind": "account",
            "id": item.get("id"),
            "state": item.get("state"),
            "reason": item.get("reason"),
            "until": item.get("paused_until"),
        }
        for item in status.get("accounts") or []
        if item.get("state") == "paused"
    ]
    return [*machines, *accounts]


def _explain(item: Item, activity: Activity) -> dict[str, Any]:
    """Add the last decision; without one, the reason is why the request entered its stage."""
    last = activity.last_about(f"request/{item['id']}")
    if last is None:
        return {**item, "why": item.get("reason"), "why_kind": "entered"}
    return {**item, "why": last.get("reason"), "why_kind": "decision", "rule": last.get("rule")}
