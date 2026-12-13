"""The stages a request may go through and the limits that apply, read from configuration and validated."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any

from astronous.common.errors import ConfigError
from astronous.common.files import read_yaml

DEFAULTS = Path(__file__).with_name("state.yaml")


@dataclass(frozen=True)
class Stage:
    """One step of the flow; `state.yaml` explains each field."""

    next: tuple[str, ...] = ()
    verdict_for: tuple[str, ...] = ()
    runs_agents: bool = False
    waits_for_person: bool = False
    before_delivery: bool = False
    bound_to_commit: bool = False


@dataclass(frozen=True)
class Roles:
    """Which stage plays each part the rules refer to, so that stage names stay free."""

    initial: str
    verification: str
    rework: str
    escalation: str
    done: str
    cancelled: str

    @property
    def terminal(self) -> tuple[str, str]:
        return self.done, self.cancelled


@dataclass(frozen=True)
class Settings:
    repository: str
    base_ref: str
    branch_template: str
    max_reworks: int
    max_infrastructure_failures: int
    retry_delay_s: float
    retry_delay_max_s: float
    max_parallel: int
    accepted_verdicts: tuple[str, ...]
    accepted_with_reason: tuple[str, ...]
    roles: Roles
    stages: Mapping[str, Stage]


def load_settings(user_file: Path) -> Settings:
    """Read the packaged defaults with the user's file, when there is one, on top."""
    return parse_settings(read_yaml(user_file, {}) or {})


def parse_settings(overrides: Mapping[str, Any]) -> Settings:
    """Combine `overrides` with the packaged defaults.

    Raises:
        ConfigError: A key is unknown, a value has the wrong type, or the stages contradict each other.
    """
    if not isinstance(overrides, Mapping):
        raise ConfigError("state: the configuration must be a mapping of keys to values")
    values = {**read_yaml(DEFAULTS), **overrides}
    _require_known(values, Settings, "state")
    stages = {name: _parse_stage(name, value) for name, value in _mapping(values, "stages").items()}
    roles = _parse_roles(_mapping(values, "roles"))
    _check_stages(stages, roles)
    _check_limits(values)
    _check_texts(values)
    verdicts = {key: _names(values[key], key) for key in ("accepted_verdicts", "accepted_with_reason")}
    return Settings(**{**values, **verdicts, "roles": roles, "stages": stages})


def _mapping(values: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    found = values[key]
    if not isinstance(found, Mapping):
        raise ConfigError(f"state.{key} must be a mapping")
    return found


def _names(value: Any, where: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ConfigError(f"state.{where} must be a list of names")
    return tuple(value)


def _require_known(values: Mapping[str, Any], kind: type, where: str) -> None:
    unknown = sorted(set(values) - {item.name for item in fields(kind)})
    if unknown:
        raise ConfigError(f"{where}: unknown key {', '.join(unknown)}")


def _parse_stage(name: str, value: Any) -> Stage:
    where = f"stages.{name}"
    if not isinstance(value, Mapping):
        raise ConfigError(f"state.{where} must be a mapping; use {{}} for a final stage")
    _require_known(value, Stage, f"state.{where}")
    following = _names(value.get("next", []), f"{where}.next")
    judged = _names(value.get("verdict_for", []), f"{where}.verdict_for")
    flags = {key: item for key, item in value.items() if key not in ("next", "verdict_for")}
    if not all(isinstance(flag, bool) for flag in flags.values()):
        raise ConfigError(f"state.{where}: {', '.join(flags)} must be true or false")
    return Stage(next=following, verdict_for=judged, **flags)


def _parse_roles(value: Mapping[str, Any]) -> Roles:
    _require_known(value, Roles, "state.roles")
    absent = [item.name for item in fields(Roles) if item.name not in value]
    if absent:
        raise ConfigError(f"state.roles: missing {', '.join(absent)}")
    return Roles(**value)


def _check_texts(values: Mapping[str, Any]) -> None:
    for key in ("repository", "base_ref", "branch_template"):
        if not isinstance(values[key], str) or not values[key]:
            raise ConfigError(f"state.{key} must be a text")
    if "{id}" not in values["branch_template"]:
        raise ConfigError("state.branch_template must contain {id}, or every request would share one branch")


def _check_limits(values: Mapping[str, Any]) -> None:
    smallest = {
        "max_reworks": 0,
        "max_infrastructure_failures": 1,
        "retry_delay_s": 0,
        "retry_delay_max_s": 0,
        "max_parallel": 0,
    }
    for key, least in smallest.items():
        value = values[key]
        # Written this way round because NaN is neither less nor more than anything.
        if isinstance(value, bool) or not isinstance(value, int | float) or not value >= least:
            raise ConfigError(f"state.{key} must be a number, {least} or more")


def _check_stages(stages: Mapping[str, Stage], roles: Roles) -> None:
    played = [getattr(roles, item.name) for item in fields(Roles)]
    _require_stages(played, stages, "roles")
    if played.count(roles.done) > 1:
        raise ConfigError(
            f"state.roles: only proof from Git leads to {roles.done}; give every other role its own stage"
        )
    for name, stage in stages.items():
        _require_stages(stage.next, stages, f"stages.{name}.next")
        if roles.done in stage.next:
            raise ConfigError(
                f"state.stages.{name}.next lists {roles.done}; only proof from Git leads there, so remove it"
            )
        if not set(stage.verdict_for) <= set(stage.next):
            raise ConfigError(f"state.stages.{name}.verdict_for lists a stage that is not in next")
        if bool(stage.next) == (name in roles.terminal):
            raise ConfigError(f"state.stages.{name}: only {' and '.join(roles.terminal)} have no next stage")
    unreachable = sorted(set(stages) - _reachable(stages, roles))
    if unreachable:
        raise ConfigError(f"state.stages: nothing leads to {', '.join(unreachable)}")


def _require_stages(names: Iterable[str], stages: Mapping[str, Stage], where: str) -> None:
    unknown = [str(name) for name in names if name not in stages]
    if unknown:
        raise ConfigError(f"state.{where}: {', '.join(unknown)} is not a stage")


def _reachable(stages: Mapping[str, Stage], roles: Roles) -> set[str]:
    reached: set[str] = set()
    # The rules enter these without an entry in `next`.
    pending = [roles.initial, roles.done, roles.escalation, roles.verification]
    while pending:
        name = pending.pop()
        if name not in reached:
            reached.add(name)
            pending.extend(stages[name].next)
    return reached
