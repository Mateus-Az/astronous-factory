"""What an item's stage history says: when its cycle ran, whether it came back, where its time went."""

from astronous.observability.metrics.model import SECONDS_PER_MINUTE, Cycle, Item, Transition
from astronous.observability.metrics.settings import Settings

TIME_KINDS = ("work_first_round", "waiting", "rework")


def finished_cycle(item: Item, settings: Settings) -> Cycle | None:
    """Return the cycle of an item that is done and has a start, else None."""
    starts = [t.start for t in item.transitions if t.stage == settings.start_stage]
    if item.stage != settings.done_stage or not starts or item.since is None or item.since < min(starts):
        return None
    return Cycle(min(starts), item.since)


def sends_back(transition: Transition, settings: Settings) -> bool:
    """A stay that sent the item back: it was a rework stage, or it ended by returning to an earlier one."""
    if transition.stage in settings.rework_stages:
        return True
    return transition.outcome in settings.return_outcomes and transition.stage != transition.outcome


def came_back(item: Item, settings: Settings) -> bool:
    """True when the item was ever sent back, or is in a rework stage, or is past its first round."""
    return (
        item.round > 1
        or item.stage in settings.rework_stages
        or any(sends_back(t, settings) for t in item.transitions)
    )


def time_split(item: Item, cycle: Cycle, settings: Settings) -> dict[str, float]:
    """Split a finished cycle into first-round work, waiting and rework, in minutes.

    Everything after the first return counts as rework, waiting included: coming back is what made it wait.
    """
    split = dict.fromkeys(TIME_KINDS, 0.0)
    returned = False
    for transition in item.transitions:
        if transition.start < cycle.start or transition.stage == settings.done_stage:
            continue
        kind = (
            "rework"
            if returned or transition.stage in settings.rework_stages
            else "waiting"
            if transition.stage in settings.waiting_stages
            else "work_first_round"
        )
        split[kind] += (transition.end - transition.start) / SECONDS_PER_MINUTE
        returned = returned or sends_back(transition, settings)
    return split
