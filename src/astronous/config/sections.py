"""Turns each resolved section into its values. What several sections must agree on is in `checks`."""

import re
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

from astronous.common.errors import ConfigError
from astronous.common.paths import may_leave
from astronous.config.model import (
    HOLD_ALL,
    Account,
    Adapter,
    Factory,
    Gate,
    Machine,
    PoolMachine,
    Project,
    Provider,
    Step,
)
from astronous.config.reader import Reader
from astronous.safety.sandbox import Level

LOOPBACK = ("127.0.0.1", "localhost")
ANY_ADDRESS = "0.0.0.0"
BUILT_IN_ADAPTER = "command"
_SANDBOX_LEVELS = tuple(level.label for level in Level)

Names = Iterable[str]


def calling_address(host: str) -> str:
    """Return the address under which a program of this computer reaches a server that listens on `host`.

    `localhost` is first tried as an IPv6 address, where nobody listens, and Windows takes two seconds to give up.
    """
    return LOOPBACK[0] if host in (ANY_ADDRESS, *LOOPBACK) else host


def parse_factory(section: Reader, folder: Path) -> Factory:
    host, port = _parse_listen(section)
    expose = section.flag("expose", False)
    hosts = section.names("hosts")
    secrets = section.child("secrets")
    limits = section.child("limits")
    factory = Factory(
        host=host,
        port=port,
        worker_secret=folder / Path(secrets.text("worker", "secrets/worker")).expanduser(),
        operator_secret=folder / Path(secrets.text("operator", "secrets/operator")).expanduser(),
        lease=section.duration("lease", "5m"),
        heartbeat=section.duration("heartbeat", "10s"),
        agents=limits.whole("agents", 40),
        queued_requests=limits.whole("queued_requests", 10_000),
        expose=expose,
        hosts=hosts,
    )
    if host not in LOOPBACK and not expose:
        section.refuse(
            "listen", f"{host} is reachable from other computers; use 127.0.0.1, or add `expose: true`"
        )
    if host == ANY_ADDRESS and not hosts:
        section.refuse(
            "listen", f"{ANY_ADDRESS} needs `hosts`, the names by which workers reach this computer"
        )
    if factory.heartbeat <= 0 or factory.lease < 3 * factory.heartbeat:
        section.refuse(
            "lease", "must be at least 3 heartbeats, or one lost message stops every agent of a machine"
        )
    _close(section, secrets, limits)
    return factory


def _parse_listen(section: Reader) -> tuple[str, int]:
    text = section.text("listen", "127.0.0.1:7410")
    match = re.fullmatch(r"([A-Za-z0-9.-]+):(\d{1,5})", text)
    if not match or int(match[2]) > 65_535:
        section.refuse("listen", f"must be an address and a port, such as 127.0.0.1:7410, not {text!r}")
        return LOOPBACK[0], 0
    return match[1], int(match[2])


def parse_people(section: Reader) -> dict[str, tuple[str, ...]]:
    return {purpose: section.names(purpose, None) for purpose in section.chosen_names()}


def parse_adapters(section: Reader) -> dict[str, Adapter]:
    if section.has(BUILT_IN_ADAPTER):
        section.refuse(BUILT_IN_ADAPTER, "this adapter is built in; choose another name")
    return {name: _parse_adapter(name, entry) for name, entry in section.children()}


def _parse_adapter(name: str, entry: Reader) -> Adapter:
    # Here and not above: the adapters import `astronous.config.units`, which would close a circle of imports.
    from astronous.adapters.model import parse_definition

    settings = entry.plain()
    try:
        parse_definition(name, settings)
    except ConfigError as error:
        for line in str(error).splitlines():
            key, _, defect = line.removeprefix(f"{entry.path}.").partition(": ")
            entry.refuse(key, defect)
    return Adapter(name, settings)


def parse_providers(section: Reader, adapters: Names) -> dict[str, Provider]:
    return {name: _parse_provider(name, entry, adapters) for name, entry in section.children()}


def _parse_provider(name: str, entry: Reader, adapters: Names) -> Provider:
    limits = entry.child("limits")
    provider = Provider(
        name=name,
        adapter=entry.text("adapter"),
        models=entry.names("models", None),
        agents=limits.whole("agents", 1),
        uses=entry.resources("uses"),
    )
    entry.check_choice("adapter", provider.adapter, "adapter", adapters)
    _close(entry, limits)
    return provider


def parse_accounts(section: Reader, providers: Names, machines: Names) -> dict[str, Account]:
    accounts = {}
    for name, entry in section.children():
        limits = entry.child("limits")
        account = Account(
            name=name,
            provider=entry.text("provider"),
            home=entry.text("home"),
            machines=entry.names("machines", None),
            agents=limits.whole("agents", 1),
            enabled=entry.flag("enabled", False),
            ceilings={name: limits.percent(name) for name in limits.chosen_names() if name != "agents"},
        )
        entry.check_choice("provider", account.provider, "provider", providers)
        for machine in account.machines:
            entry.check_choice("machines", machine, "machine", machines)
        _close(entry, limits)
        accounts[name] = account
    return accounts


def parse_machines(section: Reader) -> dict[str, Machine]:
    machines = {}
    for name, entry in section.children():
        machines[name] = Machine(
            name=name,
            capacity=entry.resources("capacity"),
            keep_free=entry.resources("keep_free"),
            wrap=entry.command("wrap", ("memory",), ()),
            sandbox=entry.text("sandbox", ""),
            workspaces=_parse_workspaces(entry),
            hold=_parse_hold(entry),
            reference=entry.flag("reference", False),
            paid=entry.flag("paid", False),
        )
        if machines[name].sandbox:
            entry.check_choice("sandbox", machines[name].sandbox, "level", _SANDBOX_LEVELS)
        if machines[name].sandbox and machines[name].wrap:
            entry.refuse("wrap", "and `sandbox` both limit what runs; keep one")
        if not machines[name].capacity:
            entry.refuse("capacity", "is required, such as {agent: 4, cpu: 8, memory: 16GB}")
        entry.close()
    return machines


def _parse_hold(entry: Reader) -> Mapping[str, tuple[str, ...]]:
    section, known = entry.child("hold"), (HOLD_ALL, *entry.child("capacity").chosen_names())
    for name in section.chosen_names():
        section.check_choice(name, name, "resource", known)
    return {name: section.command(name, ()) for name in section.chosen_names()}


def parse_gates(section: Reader) -> dict[str, Gate]:
    return {name: _parse_gate(name, entry) for name, entry in section.children()}


def _parse_gate(name: str, entry: Reader) -> Gate:
    steps, pool = entry.child("steps"), _parse_pool(entry.child("pool"))
    placeholders = ("variant", "machine") if pool else ("variant",)
    commands = tuple(Step(step, steps.command(step, placeholders)) for step in steps.chosen_names())
    if not commands:
        entry.refuse("steps", "needs at least one step, such as {unit: [npm, test]}")
    gate = Gate(
        name=name,
        steps=commands,
        timeout=entry.duration("timeout", "20m"),
        uses=entry.resources("uses"),
        variants=entry.names("variants"),
        files=entry.text("files", ""),
        unavailable=entry.exit_codes("unavailable"),
        ran=entry.text("ran", ""),
        pool=pool,
    )
    if pool and not gate.unavailable:
        entry.refuse(
            "unavailable", "is required with `pool`, or a machine that is away would count as broken code"
        )
    if may_leave(gate.ran):
        entry.refuse("ran", "must be a path inside the project")
    entry.check_placeholders("files", gate.files, ("variant",))
    if len(gate.variants) > 1 and gate.files and "{variant}" not in gate.files:
        entry.refuse("files", "needs {variant}, or one variant would count as the evidence of another")
    if not gate.variants and "{variant}" in " ".join(
        (gate.files, *(word for step in commands for word in step.command))
    ):
        entry.refuse("variants", "is required, because {variant} is used")
    entry.close()
    return gate


def _parse_pool(section: Reader) -> tuple[PoolMachine, ...]:
    found = []
    for name, entry in section.children():
        found.append(PoolMachine(name, entry.whole("slots", 1), entry.duration("wait", "0s")))
        entry.close()
    return tuple(found)


def parse_projects(section: Reader, flows: Names, gates: Names, accounts: Names) -> dict[str, Project]:
    return {name: _parse_project(name, entry, flows, gates, accounts) for name, entry in section.children()}


def _parse_project(name: str, entry: Reader, flows: Names, gates: Names, accounts: Names) -> Project:
    limits, chosen, profiles = entry.child("limits"), entry.child("gates"), entry.child("profiles")
    automatic = entry.child("automatic")
    agents = limits.whole("agents", 10)
    project = Project(
        name=name,
        repository=entry.text("repository"),
        base=entry.text("base", "origin/main"),
        flow=entry.text("flow", "standard"),
        gates={job: chosen.text(job) for job in chosen.chosen_names()},
        weight=entry.whole("weight", 1),
        agents=agents,
        open_requests=limits.whole("open_requests", agents),
        reviewers=entry.names("reviewers", ("code",)),
        profiles=_parse_profiles(profiles),
        workspace=_parse_workspace(name, entry),
        enabled=entry.flag("enabled", True),
        areas=entry.text("areas", "optional"),
        accounts=entry.names("accounts"),
        group=entry.text("group", ""),
        approves_itself=automatic.flag("approve", False),
    )
    for key in ("repository", "base"):
        if getattr(project, key).startswith("-"):
            entry.refuse(key, "must not start with `-`; Git would read it as an option")
    entry.check_choice("flow", project.flow, "flow", flows)
    entry.check_choice("areas", project.areas, "value", ("optional", "required"))
    for account in project.accounts:
        entry.check_choice("accounts", account, "account", accounts)
    for job, gate in project.gates.items():
        chosen.check_choice(job, gate, "gate", gates)
    _close(entry, limits, automatic)
    return project


def _parse_workspace(name: str, entry: Reader) -> Mapping[str, Any] | None:
    """Let the pool judge the settings of its copies; where they come from is already said by the project."""
    from astronous.execution.workspaces import parse_project

    if not entry.has("workspace"):
        return None
    settings = entry.child("workspace").plain()
    for key in ("repository", "base"):
        if key in settings:
            entry.refuse("workspace", f"`{key}` is already a key of the project")
    _judge(
        entry,
        "workspace",
        lambda: parse_project(name, {**settings, "repository": str(Path("/").resolve()), "base": "main"}),
    )
    return settings


def _parse_workspaces(entry: Reader) -> Mapping[str, Any]:
    from astronous.execution.workspaces import parse_settings

    settings = entry.child("workspaces").plain()
    if "projects" in settings:
        entry.refuse("workspaces", "a project says this itself, with `workspace`")
    _judge(entry, "workspaces", lambda: parse_settings(settings))
    return settings


def _judge(entry: Reader, key: str, parse: Callable[[], object]) -> None:
    try:
        parse()
    except ConfigError as error:
        entry.refuse(key, str(error))


def _parse_profiles(section: Reader) -> Mapping[str, tuple[str, ...]]:
    profiles = {}
    for name, entry in section.children():
        profiles[name] = entry.names("areas", None)
        entry.close()
    return profiles


def _close(*readers: Reader) -> None:
    for reader in readers:
        reader.close()
