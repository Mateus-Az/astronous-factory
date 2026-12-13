"""What the recent decisions say: the last one about each subject, the results of the checks, the work started. Pure."""

import re
from collections import Counter, deque
from collections.abc import Iterable, Mapping
from typing import Any

Event = Mapping[str, Any]
MAX_EVENTS = 5000
_RESULT = re.compile(r"\b([a-z]+)\.result is ([a-z_]+)")
_GOOD = frozenset({"passed", "approve", "found"})


class Activity:
    def __init__(self) -> None:
        self._events: deque[Event] = deque(maxlen=MAX_EVENTS)
        self._last: dict[str, Event] = {}

    def add(self, events: Iterable[Event]) -> None:
        for event in events:
            self._events.append(event)
            self._last[str(event.get("subject"))] = event
        if len(self._last) > 2 * MAX_EVENTS:
            self._last = {str(event.get("subject")): event for event in self._events}

    def last_about(self, subject: str) -> Event | None:
        return self._last.get(subject)

    def recent_moves(self, most: int) -> list[Event]:
        found = [event for event in self._events if str(event.get("action")).startswith("move:")]
        return found[: -most - 1 : -1]

    def summarize(self) -> dict[str, Any]:
        """Count check results and agents started in the decisions at hand, and say since when."""
        results: dict[str, Counter[str]] = {}
        started: Counter[str] = Counter()
        for event in self._events:
            kind, _, detail = str(event.get("action")).partition(":")
            if kind == "start_agent":
                started[detail] += 1
            elif kind == "move":
                for check, result in _RESULT.findall(str(event.get("reason"))):
                    results.setdefault(check, Counter())["passed" if result in _GOOD else "failed"] += 1
        return {
            "since": self._events[0].get("at") if self._events else None,
            "decisions": len(self._events),
            "checks": [
                {"id": check, "passed": count["passed"], "failed": count["failed"]}
                for check, count in sorted(results.items())
            ],
            "started": [{"id": role, "count": count} for role, count in sorted(started.items())],
        }
