"""Rules a single slice must satisfy, as messages. Works on the raw mapping so every problem is reported.

It does not look at other slices or the queue's dependencies; `validate` does.
"""

from collections.abc import Callable, Mapping, Set
from typing import Any

from astronous.planning.decomposer.areas import normalize_area, stays_inside_repository
from astronous.planning.decomposer.settings import Settings
from astronous.planning.decomposer.slugs import ID_PATTERN, slugify

PATH_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_./-")


def slice_key(raw: Mapping[str, Any], index: int) -> str:
    """Return the name used for a slice in messages and dependencies."""
    return str(raw.get("key") or raw.get("id") or f"s{index + 1}")


def slice_id(raw: Mapping[str, Any], key: str) -> str:
    """Return the final task id: the given one, or a slug of the title."""
    return str(raw.get("id") or slugify(str(raw.get("title") or key)))


def slice_after(raw: Mapping[str, Any]) -> list[str]:
    """Return what the slice waits for, as text; entries that are not keys or ids are left out."""
    after = raw.get("after")
    return [str(entry) for entry in after if _is_reference(entry)] if isinstance(after, list) else []


def _is_reference(value: Any) -> bool:
    return isinstance(value, str | int) and not isinstance(value, bool)


def slice_errors(raw: Mapping[str, Any], key: str, settings: Settings, queue_ids: Set[str]) -> list[str]:
    """List every rule the slice breaks, each prefixed with its key."""
    checks: tuple[Callable[[Mapping[str, Any], Settings], list[str]], ...] = (
        _text_errors,
        _area_errors,
        _criteria_errors,
        _size_errors,
        _label_errors,
    )
    found = [message for check in checks for message in check(raw, settings)]
    found += _identity_errors(slice_id(raw, key), queue_ids)
    return [f"{key}: {message}" for message in found]


def _is_text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _text_errors(raw: Mapping[str, Any], settings: Settings) -> list[str]:
    errors = [f"{name} is missing" for name in ("title", "text") if not _is_text(raw.get(name))]
    match = settings.cross_reference.search(raw["text"]) if _is_text(raw.get("text")) else None
    if match:
        # An agent picks the slice up with no memory of the others, so the text must stand alone.
        errors.append(f'text depends on another slice ("{match.group(0)}"); name the file and the method')
    return errors


def _identity_errors(task_id: str, queue_ids: Set[str]) -> list[str]:
    if not ID_PATTERN.fullmatch(task_id):
        return [f"id {task_id!r} is invalid; use lowercase letters, digits and hyphens"]
    if task_id in queue_ids:
        return [f"id {task_id} already exists in the queue"]
    return []


def _is_path(value: Any) -> bool:
    return isinstance(value, str) and bool(value) and set(value) <= PATH_CHARS


def _area_errors(raw: Mapping[str, Any], settings: Settings) -> list[str]:
    areas = raw.get("areas")
    if (
        not isinstance(areas, list)
        or not areas
        or not all(_is_path(area) and stays_inside_repository(area) for area in areas)
    ):
        return ["areas must be a non-empty list of path prefixes below the repository root, written with `/`"]
    return [
        f"area {area} is too broad and would block every other slice; narrow the prefix"
        for area in areas
        if normalize_area(area) in settings.broad_areas
    ]


def _criteria_errors(raw: Mapping[str, Any], settings: Settings) -> list[str]:
    criteria = raw.get("criteria")
    if not isinstance(criteria, list) or not criteria or not all(_is_text(item) for item in criteria):
        return ["there is no done criterion (criteria must be a non-empty list)"]
    return [
        f'criterion is vague and has no measurable proof: "{item}"'
        for item in criteria
        if settings.vague.search(item) and not settings.evidence.search(item)
    ]


def _size_errors(raw: Mapping[str, Any], settings: Settings) -> list[str]:
    errors = []
    minutes = raw.get("estimate_minutes")
    if isinstance(minutes, bool) or not isinstance(minutes, int) or not 1 <= minutes <= settings.max_minutes:
        errors.append(
            f"estimate_minutes must be a whole number from 1 to {settings.max_minutes}, got {minutes!r};"
            " split into vertical slices that can each be verified alone"
        )
    files = raw.get("expected_files")
    if files is not None and (
        isinstance(files, bool) or not isinstance(files, int) or not 0 <= files <= settings.max_files
    ):
        errors.append(f"expected_files {files!r} must be from 0 to {settings.max_files}; split the slice")
    return errors


def _label_errors(raw: Mapping[str, Any], settings: Settings) -> list[str]:
    errors = []
    if raw.get("risk") not in settings.risk_levels:
        errors.append(f"risk must be one of {', '.join(settings.risk_levels)}")
    surfaces = raw.get("surfaces")
    if not isinstance(surfaces, list) or not all(
        isinstance(item, str) and item in settings.surfaces for item in surfaces
    ):
        errors.append(f"surfaces must be a list drawn from {sorted(settings.surfaces)}")
    after = raw.get("after", [])
    if not isinstance(after, list) or not all(_is_reference(entry) for entry in after):
        errors.append("after must be a list of slice keys or task ids")
    items = raw.get("items", [])
    if not isinstance(items, list) or not all(_is_reference(entry) for entry in items):
        errors.append("items must be a list of tracker ids")
    return errors
