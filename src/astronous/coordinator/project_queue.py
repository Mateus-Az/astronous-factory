"""What a person decides about the queue of a project: whether it gives work, and in which order.

It never starts, stops or skips anything; the cycle reads the pause as a limit and the order as priority.
"""

import sqlite3
from collections.abc import Iterable, Sequence
from math import floor

from astronous.coordinator.errors import not_found
from astronous.coordinator.fairness import SECONDS_PER_POINT
from astronous.coordinator.rows import REQUEST
from astronous.coordinator.store import Change

_PAUSED = "paused/"


def set_pause(change: Change, project: str, reason: str) -> None:
    """Give no new agent to a project for `reason`, or work again when there is none. What runs goes on."""
    if reason:
        change.connection.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (_PAUSED + project, reason))
    else:
        change.connection.execute("DELETE FROM meta WHERE key = ?", (_PAUSED + project,))
    change.facts.add(f"limit/project:{project}")


def read_pauses(connection: sqlite3.Connection) -> dict[str, str]:
    """Return the paused projects, each with who paused it and why."""
    found = connection.execute(
        "SELECT key, value FROM meta WHERE substr(key, 1, ?) = ?", (len(_PAUSED), _PAUSED)
    )
    return {row["key"].removeprefix(_PAUSED): row["value"] for row in found}


def order_queue(change: Change, project: str, initial: str, requests: Sequence[str]) -> int:
    """Make the waiting requests start in this order; return how many changed their priority.

    A request that left the queue meanwhile is passed over, and one that is not named goes after the named ones.

    Raises:
        RefusalError: A request does not exist in this project.
    """
    rows = change.connection.execute(
        "SELECT id, stage, ended, since, priority FROM subjects WHERE kind = ? AND project = ?",
        (REQUEST, project),
    ).fetchall()
    known = {row["id"]: row for row in rows}
    named = list(dict.fromkeys(f"{REQUEST}/{name}" for name in requests))
    if missing := [key for key in named if key not in known]:
        raise not_found(f"request {missing[0].partition('/')[2]} in {project}")
    waiting = {key: row for key, row in known.items() if row["stage"] == initial and not row["ended"]}
    others = sorted(
        waiting.keys() - set(named),
        key=lambda key: (waiting[key]["since"] - waiting[key]["priority"] * SECONDS_PER_POINT, key),
    )
    order = [*(key for key in named if key in waiting), *others]
    priorities = rank([waiting[key]["since"] for key in order])
    changed = [
        (item, key) for key, item in zip(order, priorities, strict=True) if waiting[key]["priority"] != item
    ]
    change.connection.executemany("UPDATE subjects SET priority = ? WHERE id = ?", changed)
    change.due.update(key for _, key in changed)
    return len(changed)


def rank(arrivals: Iterable[float]) -> list[int]:
    """Return the smallest priorities, from 0, that make requests with these arrival times start in this order.

    Waiting counts as priority too, so a late request needs more points to pass one that waits for days.
    """
    priorities: list[int] = []
    behind: float | None = None
    for since in reversed(list(arrivals)):
        least = 0 if behind is None else priorities[-1] + floor((since - behind) / SECONDS_PER_POINT) + 1
        priorities.append(max(least, priorities[-1] if priorities else 0))
        behind = since
    return priorities[::-1]
