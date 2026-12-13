"""Loads the catalog of machines and the samples file. Validates shape only; it never contacts a machine."""

from collections.abc import Mapping
from dataclasses import asdict, fields, replace
from pathlib import Path
from typing import Any

from astronous.common.errors import ConfigError, StateError
from astronous.common.files import read_json, read_yaml
from astronous.routing.machines.model import Catalog, Machine, MinimumFree, Policy, Sample, WorkKind
from astronous.routing.machines.records import build, finite_number

DEFAULTS = Path(__file__).with_name("defaults.yaml")
_SECTIONS = {"work_kinds", "policy", "machines"}


def load_catalog(path: Path) -> Catalog:
    """Read the user's configuration over the defaults. A missing file gives a catalog with no machine.

    Raises:
        ConfigError: The file is malformed or contradicts itself.
    """
    return parse_catalog(read_yaml(path) or {}, str(path))


def parse_catalog(config: object, where: str) -> Catalog:
    user = _mapping(config, where)
    if unknown := sorted(str(key) for key in user.keys() - _SECTIONS):
        raise ConfigError(f"{where}: unknown section {', '.join(unknown)}")
    defaults = _mapping(read_yaml(DEFAULTS), str(DEFAULTS))
    policy = _parse_policy(defaults["policy"], user.get("policy") or {}, f"{where}: policy")
    kinds = _mapping(user.get("work_kinds") or defaults["work_kinds"], f"{where}: work_kinds")
    work_kinds = {name: build(WorkKind, kind or {}, f"{where}: {name}") for name, kind in kinds.items()}
    machines = _parse_machines(user.get("machines") or [], policy, where)
    catalog = Catalog(machines, work_kinds, policy)
    for machine in machines.values():
        _check_machine(machine, catalog, f"{where}: machine {machine.id}")
    return catalog


def load_samples(path: Path) -> dict[str, Sample]:
    """Read `{"machines": {id: reading}}`, written by whatever measures the machines.

    Raises:
        StateError: The file is missing or is not a samples file. No reading never means "free".
    """
    content = read_json(path)
    if content is None:
        raise StateError(f"{path} does not exist; write the machine readings there first")
    machines = content.get("machines") if isinstance(content, dict) else None
    if not isinstance(machines, dict):
        raise StateError(f'{path} has no "machines" object; write {{"machines": {{id: reading}}}}')
    return {str(name): parse_sample(reading) for name, reading in machines.items()}


def parse_sample(reading: object) -> Sample:
    """Keep what is usable. One broken reading restricts its own machine and nothing else."""
    data = reading if isinstance(reading, Mapping) else {}
    numbers = {item.name: finite_number(data.get(item.name)) for item in fields(Sample)}
    usable = {name: number for name, number in numbers.items() if number is not None and number >= 0}
    return build(
        Sample, {"measured_at": None, **usable, "reachable": data.get("reachable") is True}, "sample"
    )


def _parse_policy(defaults: Mapping[str, Any], user: object, where: str) -> Policy:
    given = _mapping(user, where)
    minimum_free = {**defaults["minimum_free"], **_mapping(given.get("minimum_free") or {}, where)}
    merged = {**defaults, **given, "minimum_free": build(MinimumFree, minimum_free, f"{where}.minimum_free")}
    policy = build(Policy, merged, where)
    if policy.probe_failures_to_exclude < 1:
        raise ConfigError(
            f"{where}.probe_failures_to_exclude must be 1 or more, or every machine is out at once"
        )
    return policy


def _parse_machines(entries: object, policy: Policy, where: str) -> dict[str, Machine]:
    if not isinstance(entries, list):
        raise ConfigError(f"{where}: machines must be a list")
    machines: dict[str, Machine] = {}
    for entry in entries:
        machine = _parse_machine(_mapping(entry, f"{where}: machines"), policy, where)
        if machine.id in machines:
            raise ConfigError(f"{where}: machine {machine.id} appears twice")
        machines[machine.id] = machine
    return machines


def _parse_machine(entry: Mapping[str, Any], policy: Policy, where: str) -> Machine:
    label = f"{where}: machine {entry.get('id')}"
    own_minimum = _mapping(entry.get("minimum_free") or {}, label)
    minimum_free = build(MinimumFree, {**asdict(policy.minimum_free), **own_minimum}, f"{label}.minimum_free")
    machine = build(Machine, {**entry, "minimum_free": minimum_free}, label)
    return machine if machine.name else replace(machine, name=machine.id)


def _check_machine(machine: Machine, catalog: Catalog, where: str) -> None:
    if unknown := sorted(set(machine.work) - catalog.work_kinds.keys()):
        known = ", ".join(sorted(catalog.work_kinds))
        raise ConfigError(f"{where}: unknown work {', '.join(unknown)}; use {known}")
    kinds = [catalog.work_kinds[work] for work in machine.work]
    if any(kind.uses_gpu for kind in kinds) and not machine.gpu_host:
        raise ConfigError(f"{where}: GPU work needs gpu_host, the address that sees the GPU")
    if any(kind.measures_time for kind in kinds) and not catalog.policy.reference_environment:
        raise ConfigError(f"{where}: work that measures time needs policy.reference_environment")
    if not machine.max_jobs or not machine.memory_per_job_gb:
        raise ConfigError(f"{where}: max_jobs and memory_per_job_gb must be above zero")


def _mapping(value: object, where: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ConfigError(f"{where}: expected a mapping, got {type(value).__name__}")
    return value
