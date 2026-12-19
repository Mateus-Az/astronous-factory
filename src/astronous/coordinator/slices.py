"""Says which request is broad and whether the plan an agent wrote for it is sound. Pure.

A declared limit decides the first and `planning.decomposer` the second. `splitting` opens the slices.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from astronous.coordinator.rows import SubjectRow
from astronous.planning.decomposer import Request, build_settings, decompose
from astronous.planning.decomposer.rules import slice_after, slice_id, slice_key

PLANNER = "planner"
PLAN_RESULT = "plan.result"
PLAN_ANSWER = "plan.answer"
SLICE_OF = "slice_of"
"""Key of a record: the request a slice was cut from."""
_MOST_SHOWN = 10_000
"""Characters of a plan a person can be expected to read before deciding."""


@dataclass(frozen=True)
class Slice:
    key: str
    title: str
    text: str
    done_when: str
    areas: tuple[str, ...]
    risk: str
    after: tuple[str, ...]


def is_broad(row: SubjectRow, rules: Mapping[str, Any] | None) -> bool:
    """Say whether a declared limit makes a new request one for the planner. A slice is never cut again."""
    if not rules or row.round > 1 or row.commit or SLICE_OF in row.record:
        return False
    settings = build_settings(rules)
    most_areas, most_characters = settings.broad_from_areas, settings.broad_from_characters
    return bool(
        (most_areas and len(row.state["areas"]) >= most_areas)
        or (most_characters and len(row.plan.get("text", "")) >= most_characters)
    )


def describe_limits(rules: Mapping[str, Any] | None) -> str:
    """Return what the planner has to know of the rules that will check its plan."""
    settings = build_settings(rules)
    return (
        f"Limits of a slice: estimate_minutes up to {settings.max_minutes}, expected_files up to {settings.max_files}; "
        f"surfaces from {', '.join(sorted(settings.surfaces))}; risk from {', '.join(settings.risk_levels)}; "
        f"areas below, and never equal to, {', '.join(sorted(settings.broad_areas))}."
    )


def read_slices(title: str, found: object, rules: Mapping[str, Any] | None) -> tuple[list[Slice], list[str]]:
    """Return the slices of a plan, blockers first, or every error that makes it unusable."""
    if not isinstance(found, list) or not all(isinstance(item, Mapping) for item in found):
        return [], ["`slices` must be a list of objects"]
    if len(found) < 2:
        return [], ["a split needs at least two slices; answer WHOLE when one is enough"]
    raws = [dict(item) for item in found]
    keys = [slice_key(raw, position) for position, raw in enumerate(raws)]
    decision = decompose(Request(summary=title, slices=raws), (), build_settings(rules), 0.0)
    if decision.errors:
        return [], list(decision.errors)
    by_id = {slice_id(raw, key): (key, raw) for key, raw in zip(keys, raws, strict=True)}
    slices = [_slice(*by_id[name]) for name in decision.order]
    if len(describe_slices(slices)) > _MOST_SHOWN:
        return [], [f"the plan is too long for a person to judge; keep it below {_MOST_SHOWN} characters"]
    return slices, []


def describe_slices(slices: Sequence[Slice]) -> str:
    """Return the plan as the person who decides reads it."""
    return "\n".join(
        f"{number}. {item.title} [{', '.join(item.areas)}]"
        + (f", after {', '.join(item.after)}" if item.after else "")
        + f": {item.done_when}".replace("\n", "; ")
        for number, item in enumerate(slices, start=1)
    )


def _slice(key: str, raw: Mapping[str, Any]) -> Slice:
    return Slice(
        key=key,
        title=str(raw["title"]),
        text=str(raw["text"]).strip(),
        done_when="\n".join(f"- {criterion}" for criterion in raw["criteria"]),
        areas=tuple(str(area) for area in raw["areas"]),
        risk=str(raw["risk"]),
        after=tuple(slice_after(raw)),
    )
