"""In which order waiting work gets the next places. Pure: the same candidates give the same order.

Work in progress goes first, because finishing frees more than starting. Then projects take turns by weight, and inside
a project what already started goes first, then what is nearer to the end: a review is short and lets work out, while
another build only adds to what waits for a review. Then waiting time and priority are added up, so that nothing waits
forever.
"""

import heapq
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass

SECONDS_PER_POINT = 1800.0
"""One point of priority is worth this much waiting."""

Turn = tuple[bool, int, float, str]


@dataclass(frozen=True)
class Candidate:
    subject: str
    project: str
    since: float
    priority: int = 0
    has_started: bool = False
    in_progress: bool = False
    stage: int = 0
    """How far it is in the flow; a higher one is nearer to the end."""

    @property
    def turn(self) -> Turn:
        """Position inside the project. It does not depend on the present time, so it never has to be recomputed."""
        return (
            not self.has_started,
            -self.stage,
            self.since - self.priority * SECONDS_PER_POINT,
            self.subject,
        )


@dataclass(frozen=True)
class Share:
    in_use: int = 0
    weight: int = 1


def order(candidates: Iterable[Candidate], shares: Mapping[str, Share]) -> list[Candidate]:
    """Sort candidates by who gets the next place, then the one after it, and so on."""
    ordered = sorted(candidates, key=lambda candidate: candidate.turn)
    result: list[Candidate] = []
    for in_progress in (True, False):
        queues: dict[str, list[Candidate]] = {}
        for candidate in ordered:
            if candidate.in_progress is in_progress:
                queues.setdefault(candidate.project, []).append(candidate)
        result += take_turns({project: iter(queue) for project, queue in queues.items()}, shares)
    return result


def take_turns(queues: Mapping[str, Iterator[Candidate]], shares: Mapping[str, Share]) -> Iterator[Candidate]:
    """Give each place to the project with the least in use for its weight; queues are read only as needed."""
    heap = []
    for project in queues:
        share = shares.get(project, Share())
        heap.append((share.in_use / share.weight, project))
    heapq.heapify(heap)
    while heap:
        load, project = heapq.heappop(heap)
        candidate = next(queues[project], None)
        if candidate:
            # Put back before the caller stops reading, so that a partial read leaves nothing half done.
            heapq.heappush(heap, (load + 1 / shares.get(project, Share()).weight, project))
            yield candidate
