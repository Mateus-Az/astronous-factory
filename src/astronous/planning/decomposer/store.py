"""The only module that touches disk: reads the queue snapshot, saves plans. Decides nothing."""

from pathlib import Path
from typing import Any

import yaml

from astronous.common.errors import ConfigError, StateError
from astronous.common.files import exclusive_lock, read_json, read_yaml, write_json, write_text
from astronous.planning.decomposer.model import Decision, QueueTask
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
        areas=tuple(map(str, entry.get("areas") or ())),
        state=str(entry.get("state", "queued")),
        items=tuple(map(str, entry.get("items") or ())),
        risk=str(entry.get("risk", "medium")),
        surfaces=tuple(map(str, entry.get("surfaces") or ())),
    )


def save_decision(decision: Decision, settings: Settings) -> Path:
    """Write the plan, then record that the parent was replaced. Each file is replaced in one step.

    Raises:
        StateError: A plan with this id exists, or the registry is corrupt or could not be written.
    """
    plan_path = settings.plans_dir / f"{decision.id}.yaml"
    with exclusive_lock(settings.plans_dir.with_name(settings.plans_dir.name + ".lock")):
        if plan_path.exists():
            raise StateError(f"{plan_path} already exists; wait a second and run again")
        write_text(plan_path, yaml.safe_dump(decision.to_dict(), allow_unicode=True, sort_keys=False))
    if decision.parent:
        _record_parent(settings.registry_file, decision, plan_path)
    return plan_path


def _record_parent(registry: Path, decision: Decision, plan_path: Path) -> None:
    with exclusive_lock(registry.with_name(registry.name + ".lock")):
        entries = read_json(registry, default={})
        entries[decision.parent] = {
            "replaced_by": list(decision.order),
            "at": decision.created_at,
            "plan": decision.id,
        }
        try:
            write_json(registry, entries)
        except OSError as error:
            raise StateError(
                f"plan saved at {plan_path} but the registry {registry} failed: {error}"
            ) from error
