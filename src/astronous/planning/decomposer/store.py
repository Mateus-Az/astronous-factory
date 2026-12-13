"""The only module that touches disk: reads the queue snapshot, saves plans. Decides nothing."""

from contextlib import nullcontext
from pathlib import Path
from typing import Any

import yaml

from astronous.common.errors import ConfigError, StateError
from astronous.common.files import exclusive_lock, read_json, read_yaml, write_json, write_text
from astronous.planning.decomposer.model import REFUSED, Decision, QueueTask
from astronous.planning.decomposer.settings import Settings


def read_queue(path: Path | None) -> list[QueueTask]:
    """Read a snapshot `{tasks: [{id, areas, state, items, risk, surfaces}]}`; no path means an empty queue.

    Raises:
        ConfigError: The file is missing, or an entry has no id.
    """
    if path is None:
        return []
    data = read_yaml(path)
    if data is None:
        raise ConfigError(f"queue snapshot {path} does not exist; produce it or unset queue_file")
    entries = data.get("tasks") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise ConfigError(f"{path} must hold a `tasks` list")
    return [_queue_task(entry, path) for entry in entries]


def _queue_task(entry: Any, path: Path) -> QueueTask:
    if not isinstance(entry, dict) or not entry.get("id"):
        raise ConfigError(f"{path}: every queue entry needs an id")
    return QueueTask(
        id=str(entry["id"]),
        areas=_strings(entry, "areas", path),
        state=str(entry.get("stage", "queue")),
        items=_strings(entry, "items", path),
        risk=str(entry.get("risk", "medium")),
        surfaces=_strings(entry, "surfaces", path),
    )


def _strings(entry: dict[str, Any], key: str, path: Path) -> tuple[str, ...]:
    value = entry.get(key) or []
    if not isinstance(value, list):
        raise ConfigError(
            f"{path}: `{key}` of {entry['id']} must be a list, not text; write `[{value}]` for one entry"
        )
    return tuple(map(str, value))


def save_decision(decision: Decision, settings: Settings) -> Path:
    """Write the plan, then record that the parent was replaced. Each file is replaced in one step.

    Raises:
        StateError: The decision was refused, a plan with this id exists, the parent was already split, or the
            registry is corrupt or could not be written.
    """
    if decision.outcome == REFUSED:
        raise StateError(f"plan {decision.id} was refused and is not saved; fix the errors it lists")
    registry = settings.registry_file
    plan_file = settings.plans_dir / f"{decision.id}.yaml"
    if decision.parent and registry.resolve() in (plan_file.resolve(), settings.plans_dir.resolve()):
        raise StateError(f"the parent registry {registry} needs a file of its own; change registry_file")
    with exclusive_lock(registry.with_name(registry.name + ".lock")) if decision.parent else nullcontext():
        entries = _read_registry(registry) if decision.parent else {}
        if decision.parent in entries:
            raise StateError(
                f"parent {decision.parent} was already split by plan {entries[decision.parent]['plan']}"
            )
        plan_path = _write_plan(decision, settings, finishing=bool(decision.parent))
        if decision.parent:
            _record_parent(registry, entries, decision.parent, decision, plan_path)
    return plan_path


def _write_plan(decision: Decision, settings: Settings, finishing: bool) -> Path:
    """Write the plan file. With `finishing`, the same plan left by an interrupted save is taken as written."""
    plan_path = settings.plans_dir / f"{decision.id}.yaml"
    text = yaml.safe_dump(decision.to_dict(), allow_unicode=True, sort_keys=False)
    with exclusive_lock(settings.plans_dir.with_name(settings.plans_dir.name + ".lock")):
        if plan_path.exists():
            if finishing and plan_path.read_bytes() == text.encode("utf-8"):
                return plan_path
            raise StateError(f"{plan_path} already exists; wait a second and run again")
        write_text(plan_path, text)
    return plan_path


def _read_registry(registry: Path) -> dict[str, Any]:
    entries = read_json(registry, default={})
    if not isinstance(entries, dict):
        raise StateError(f"the registry {registry} is damaged; it must hold a JSON object")
    return entries


def _record_parent(
    registry: Path, entries: dict[str, Any], parent: str, decision: Decision, plan_path: Path
) -> None:
    entries[parent] = {
        "replaced_by": list(decision.order),
        "at": decision.created_at,
        "plan": decision.id,
    }
    try:
        write_json(registry, entries)
    except OSError as error:
        raise StateError(f"plan saved at {plan_path} but the registry {registry} failed: {error}") from error
