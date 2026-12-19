"""Compares the active configuration with a new one: what changes, what cannot change now, and what needs a restart."""

from collections.abc import Iterator, Mapping
from dataclasses import dataclass, fields, is_dataclass

from astronous.config.model import Configuration

RESTART_ONLY = frozenset({"factory.host", "factory.port", "factory.worker_secret", "factory.operator_secret"})
_SECTIONS = (
    "factory",
    "people",
    "adapters",
    "providers",
    "accounts",
    "machines",
    "gates",
    "projects",
    "rules",
)


@dataclass(frozen=True)
class Busy:
    """Names with open work. They may change, but not disappear."""

    projects: frozenset[str] = frozenset()
    machines: frozenset[str] = frozenset()
    accounts: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Change:
    changes: tuple[str, ...]
    """One line per difference, safe to show: the configuration holds paths of secrets, never secrets."""
    refusals: tuple[str, ...]
    """Not empty means that the active configuration must stay."""
    restart: tuple[str, ...]
    """Settings that keep their old value until the coordinator restarts."""


def difference(active: Configuration, new: Configuration, busy: Busy) -> Change:
    changes = [*_changed_settings(active, new), *_changed_flows(active, new)]
    paths = {line.partition(":")[0] for line in changes}
    return Change(
        changes=tuple(sorted(changes)),
        refusals=tuple(_refusals(active, new, busy)),
        restart=tuple(sorted(paths & RESTART_ONLY)),
    )


def _changed_settings(active: Configuration, new: Configuration) -> Iterator[str]:
    for section in _SECTIONS:
        before = dict(_flatten(getattr(active, section), section))
        after = dict(_flatten(getattr(new, section), section))
        for path in sorted(before.keys() | after.keys()):
            if path not in before:
                yield f"{path}: added {after[path]}"
            elif path not in after:
                yield f"{path}: removed"
            elif before[path] != after[path]:
                yield f"{path}: {before[path]} -> {after[path]}"


def _changed_flows(active: Configuration, new: Configuration) -> Iterator[str]:
    for name in sorted(active.flows.keys() | new.flows.keys()):
        if name not in new.flows:
            yield f"flows.{name}: removed"
        elif name not in active.flows:
            yield f"flows.{name}: added"
        elif active.flows[name].hash != new.flows[name].hash:
            yield f"flows.{name}: changed; inactive until `astronous activate {name}`"


def _refusals(active: Configuration, new: Configuration, busy: Busy) -> Iterator[str]:
    for section in ("projects", "machines", "accounts"):
        removed = getattr(active, section).keys() - getattr(new, section).keys()
        for name in sorted(removed & getattr(busy, section)):
            yield f"{section}.{name}: has open work and cannot be removed; drain it first"


def _flatten(value: object, path: str) -> Iterator[tuple[str, str]]:
    if is_dataclass(value):
        for item in fields(value):
            yield from _flatten(getattr(value, item.name), f"{path}.{item.name}")
    elif isinstance(value, Mapping) and value:
        for key, item in value.items():
            yield from _flatten(item, f"{path}.{key}")
    else:
        yield path, _show(value)


def _show(value: object) -> str:
    if isinstance(value, tuple | list):
        return f"[{', '.join(_show(item) for item in value)}]"
    return str(value)
