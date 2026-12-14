"""Finds what no single section shows: a job that fits no machine, a flow without its gates, work nobody may do, a path that names no file."""

import fnmatch
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from astronous.common.errors import AstronousError, ConfigError
from astronous.config.model import Account, Adapter, Gate, Machine, Project, Provider, Resources
from astronous.config.reader import Reader
from astronous.config.rules import parse_model_policy
from astronous.engine.actions import ActionKind
from astronous.engine.facts import declared_job
from astronous.engine.flow import Flow
from astronous.knowledge.rulebook.model import Item
from astronous.knowledge.rulebook.paths import ProjectFiles, missing, warning
from astronous.quality.roles import load_config
from astronous.routing.model_policy.policy import ANY_ROLE, Policy

WORKER_JOBS = frozenset({"assemble", "isolate"})
"""Jobs the worker does with Git alone. Every other job a flow runs needs a gate from the project."""
REFERENCE_JOB = "tests"
PREVIEW_JOB = "preview"
"""The job that takes the pictures of one request, before its reviewers judge it."""


@dataclass(frozen=True)
class Parts:
    """The sections that depend on each other."""

    adapters: Mapping[str, Adapter]
    providers: Mapping[str, Provider]
    accounts: Mapping[str, Account]
    machines: Mapping[str, Machine]
    flows: Mapping[str, Flow]
    gates: Mapping[str, Gate]
    projects: Mapping[str, Project]


def check_parts(root: Reader, parts: Parts, home: Path) -> None:
    """Refuse contradictions and warn about what will leave work waiting."""
    if root.child("machines").is_sound():
        _check_capacity(root, parts)
        _check_reference(root, parts)
    _check_pools(root.child("gates"), parts)
    _check_project_gates(root.child("projects"), parts)
    _check_reviewers(root.child("projects"), parts)
    _check_ceilings(root, parts)
    _warn_about_paths(root, parts, home)
    _warn_about_accounts(root, parts)
    _warn_about_conversations(root, parts)
    _warn_about_policy(root, parts)


def _check_ceilings(root: Reader, parts: Parts) -> None:
    """Refuse a ceiling that nothing would ever measure: a person would believe that the account is protected."""
    for account in parts.accounts.values():
        provider = parts.providers.get(account.provider)
        adapter = parts.adapters.get(provider.adapter) if provider else None
        if adapter is None:
            continue
        reading = adapter.settings.get("quota_reading")
        windows = reading.get("windows") if isinstance(reading, Mapping) else None
        limits = root.child("accounts").child(account.name).child("limits")
        for name in account.ceilings:
            if not windows:
                limits.refuse(
                    name, f"adapter {adapter.name} has no `quota_reading`, so nobody reads this window"
                )
            else:
                limits.check_choice(name, name, "quota window", windows)


def _check_capacity(root: Reader, parts: Parts) -> None:
    machines = parts.machines.values()
    gates = root.child("gates")
    for gate in parts.gates.values():
        if obstacle := _obstacle(gate.uses, machines):
            gates.child(gate.name).refuse("uses", obstacle)
    providers = root.child("providers")
    for provider in parts.providers.values():
        names = {
            name
            for item in parts.accounts.values()
            if item.provider == provider.name
            for name in item.machines
        }
        hosts = [machine for machine in machines if machine.name in names]
        if hosts and (obstacle := _obstacle(provider.uses, hosts)):
            providers.child(provider.name).refuse("uses", f"{obstacle}, among the machines of its accounts")


def _obstacle(uses: Resources, machines: Iterable[Machine]) -> str:
    """Return why no machine can ever do the job, or an empty text."""
    available = [_usable(machine) for machine in machines]
    if any(all(usable.get(name, 0) >= amount for name, amount in uses.items()) for usable in available):
        return ""
    for name, amount in sorted(uses.items()):
        most = max((usable.get(name, 0) for usable in available), default=0)
        if most < amount:
            return f"no machine can offer {name}: {amount}; the most is {most}"
    return "no single machine can offer all of it at once"


def _usable(machine: Machine) -> dict[str, int]:
    return {name: amount - machine.keep_free.get(name, 0) for name, amount in machine.capacity.items()}


def _check_pools(gates: Reader, parts: Parts) -> None:
    """Refuse two numbers of slots for one machine: its slots are shared by every gate that names it."""
    slots: dict[str, int] = {}
    for gate in parts.gates.values():
        for machine in gate.pool:
            if slots.setdefault(machine.name, machine.slots) != machine.slots:
                entry = gates.child(gate.name).child("pool").child(machine.name)
                entry.refuse(
                    "slots", f"another gate gives {machine.name} {slots[machine.name]}; use one number"
                )


def _check_reference(root: Reader, parts: Parts) -> None:
    """The tests that count run on a reference machine, so one must exist and be large enough."""
    references = [machine for machine in parts.machines.values() if machine.reference]
    used = {
        project.gates[REFERENCE_JOB] for project in parts.projects.values() if REFERENCE_JOB in project.gates
    }
    if used and not references:
        root.refuse(
            "machines", f"none has `reference: true`, and only such a machine runs the {REFERENCE_JOB}"
        )
        return
    gates = root.child("gates")
    for name in sorted(used):
        gate = parts.gates.get(name)
        fits_somewhere = gate is not None and not _obstacle(gate.uses, parts.machines.values())
        if gate and fits_somewhere and (obstacle := _obstacle(gate.uses, references)):
            gates.child(name).refuse(
                "uses", f"{obstacle}, among the reference machines that run the {REFERENCE_JOB}"
            )


def _check_project_gates(projects: Reader, parts: Parts) -> None:
    for project in parts.projects.values():
        flow = parts.flows.get(project.flow)
        if flow is None:
            continue
        entry = projects.child(project.name)
        needed = _gate_jobs(flow)
        optional = {declared_job(name) for name in flow.facts}
        if missing := sorted(needed - optional - set(project.gates)):
            entry.refuse("gates", f"flow {project.flow} runs {', '.join(missing)}; name a gate for each")
        for job in sorted(set(project.gates) - needed):
            entry.child("gates").refuse(
                job, f"flow {project.flow} never runs this job; it runs {', '.join(sorted(needed))}"
            )


def _check_reviewers(projects: Reader, parts: Parts) -> None:
    """Refuse a reviewer that could never answer: its requests would wait in the review for ever."""
    roles = load_config()
    for project in parts.projects.values():
        for name in project.reviewers:
            try:
                role = roles.role(name)
            except AstronousError as error:
                projects.child(project.name).refuse("reviewers", str(error))
                continue
            if role.images and PREVIEW_JOB not in project.gates:
                projects.child(project.name).refuse(
                    "reviewers",
                    f"{name} needs pictures, and a request has none before its batch; name a gate for "
                    f"`{PREVIEW_JOB}` that takes them, or remove the role",
                )


def _gate_jobs(flow: Flow) -> frozenset[str]:
    stages = (stage for subject in flow.subjects.values() for stage in subject.stages.values())
    jobs = {rule.job for stage in stages for rule in stage.rules if rule.do is ActionKind.RUN}
    return frozenset(jobs - WORKER_JOBS)


def _warn_about_paths(root: Reader, parts: Parts, home: Path) -> None:
    """Warn about a rule, a skill or a profile area that fits no file: nobody receives it, or no request picks it."""
    items, problem = _rulebook_items(home)
    if problem:
        root.child("rules").warn("rulebook", problem)
    has_paths = any(item.scope.path for item in items)
    if has_paths or any(project.profiles for project in parts.projects.values()):
        sources = {
            project.name: files
            for project in parts.projects.values()
            if (files := _project_files(project.repository)) is not None
        }
        _warn_about_profile_areas(root, parts, sources)
        _warn_about_rule_paths(root, items, ProjectFiles(sources))


def _warn_about_profile_areas(root: Reader, parts: Parts, sources: Mapping[str, tuple[str, ...]]) -> None:
    """Name an area that fits no file of its project: it never picks the profile for that file."""
    profiles = root.child("projects")
    for project in parts.projects.values():
        files = sources.get(project.name)
        if files is None:
            continue
        entry = profiles.child(project.name).child("profiles")
        for name, areas in project.profiles.items():
            for area in areas:
                if not any(fnmatch.fnmatchcase(path, area) for path in files):
                    entry.child(name).warn("areas", warning(area))


def _warn_about_rule_paths(root: Reader, items: Iterable[Item], sources: ProjectFiles) -> None:
    """Name a rule or skill path that fits no file of its projects: no request reaches it."""
    for item in items:
        paths = sources.for_scope(item.scope.project)
        if paths is None:
            continue
        for pattern in missing(item.scope.path, paths):
            root.warn("", f"{item.key}: the path pattern {warning(pattern)}")


def _rulebook_items(home: Path) -> tuple[tuple[Item, ...], str]:
    """Return the rules and skills a person has, and why they could not be read, if they could not."""
    from astronous.knowledge.rulebook.folders import read_rulebook
    from astronous.knowledge.rulebook.loader import read_item
    from astronous.knowledge.rulebook.model import RulebookError
    from astronous.knowledge.rulebook.wiring import read_settings

    try:
        settings = read_settings(home)
    except ConfigError as error:
        return (), f"is not read, so no rule path is checked: {error}"
    items = []
    for key, files in read_rulebook(settings.folder or home / "rulebook").items.items():
        try:
            items.append(read_item(key, files))
        except RulebookError:
            continue
    return tuple(items), ""


def _project_files(repository: str) -> tuple[str, ...] | None:
    """Return the files of a project that is a Git worktree on this disk; None when the machine does not have it."""
    from astronous.knowledge.rulebook.wiring import project_files

    folder = Path(repository).expanduser()
    if not repository or not folder.is_dir():
        return None
    found = project_files(folder)
    return found[1] if found else None


def _warn_about_conversations(root: Reader, parts: Parts) -> None:
    """A round that failed may get a stronger model or effort, and some conversations cannot change theirs."""
    for adapter in parts.adapters.values():
        start, resume = (str(adapter.settings.get(key, "")) for key in ("start", "resume"))
        lost = [word for word in ("{model}", "{effort}") if word in start and word not in resume]
        if resume and lost:
            root.child("adapters").child(adapter.name).warn(
                "resume",
                f"does not name {' and '.join(lost)}, so a round that needs another one starts without its conversation",
            )


def _warn_about_accounts(root: Reader, parts: Parts) -> None:
    enabled = [account for account in parts.accounts.values() if account.enabled]
    projects = dict.fromkeys(
        project.group or project.name for project in parts.projects.values() if project.enabled
    )
    if projects and not enabled:
        root.warn(
            "accounts", f"none is enabled, so {', '.join(projects)} will wait; a person sets `enabled: true`"
        )
    for provider in parts.providers.values():
        count = sum(account.provider == provider.name for account in parts.accounts.values())
        if count < 2:
            entry = root.child("providers").child(provider.name)
            entry.warn(
                "",
                f"has {count or 'no'} account; its work stops when that quota ends"
                if count
                else "has no account",
            )


def _warn_about_policy(root: Reader, parts: Parts) -> None:
    """Warn about what the model policy can decide and the rest of the file would silently drop."""
    rules = root.child("rules")
    if not rules.is_sound() or not root.child("providers").is_sound():
        return
    try:
        policy = parse_model_policy(rules.child("model_policy").plain())
    except ConfigError:
        return
    _warn_about_placeholders(root, parts, policy)
    _warn_about_names(root, parts, policy)
    _warn_about_ladder(root, parts, policy)
    _warn_about_roles(root, parts, policy)


def _warn_about_placeholders(root: Reader, parts: Parts, policy: Policy) -> None:
    ladders = {"model": policy.model_ladder, "effort": policy.effort_ladder}
    cells = [cell for row in policy.defaults.values() for cell in row.values()]
    varies = []
    for field, ladder in ladders.items():
        chosen = {str(getattr(cell, field)) for cell in cells}
        for value in tuple(chosen):
            if value in ladder:
                chosen.update(ladder[ladder.index(value) :])
        chosen.update(rule.force[field] for rule in policy.required if field in rule.force)
        if len(chosen) > 1:
            varies.append(field)
    for name in sorted({provider.adapter for provider in parts.providers.values()}):
        adapter = parts.adapters.get(name)
        if adapter is None:
            continue
        given = f"{adapter.settings.get('start', '')} {adapter.settings.get('environment', '')}"
        if lost := [f"{{{field}}}" for field in varies if f"{{{field}}}" not in given]:
            root.child("adapters").child(name).warn(
                "start",
                f"does not name {' and '.join(lost)}, so what the model policy decides there never reaches "
                "the command",
            )


def _warn_policy(root: Reader, path: tuple[str, ...], defect: str) -> None:
    """Warn at the line of the setting; the bundled policy has none here, so then at the providers."""
    entry = root.child("rules").child("model_policy")
    if not entry.has(path[0]):
        root.warn("providers", f"the bundled model policy's {path[0]}: {defect}")
        return
    for key in path[:-1]:
        entry = entry.child(key)
    entry.warn(path[-1], defect)


def _warn_about_names(root: Reader, parts: Parts, policy: Policy) -> None:
    listed = {name: provider.models for name, provider in parts.providers.items()}
    everywhere = {model for models in listed.values() for model in models}
    named: list[tuple[tuple[str, ...], str | None, str | None]] = [
        (("defaults", role, risk), cell.provider, cell.model)
        for role, row in policy.defaults.items()
        for risk, cell in row.items()
    ]
    named += [
        (("required",), rule.force.get("provider"), rule.force.get("model")) for rule in policy.required
    ]
    named += [(("ladders", "model"), None, model) for model in policy.model_ladder]
    for path, provider, model in named:
        if provider and provider not in listed:
            _warn_policy(root, path, f"provider {provider} is not configured")
        elif model and provider and model not in listed[provider]:
            _warn_policy(root, path, f"provider {provider} does not list the model {model}")
        elif model and model not in everywhere:
            _warn_policy(root, path, f"no provider lists the model {model}")


def _warn_about_ladder(root: Reader, parts: Parts, policy: Policy) -> None:
    ladder = policy.model_ladder
    everywhere = {model for provider in parts.providers.values() for model in provider.models}
    for row in policy.defaults.values():
        for cell in row.values():
            provider = parts.providers.get(cell.provider)
            if provider is None or cell.model not in provider.models or cell.model not in ladder:
                continue
            for model in ladder[ladder.index(cell.model) + 1 :]:
                # A model that no provider lists already has its own warning.
                if model in everywhere and model not in provider.models:
                    _warn_policy(
                        root,
                        ("ladders", "model"),
                        f"a retry climbs from {cell.model} to {model}, which {provider.name} does not list",
                    )


def _warn_about_roles(root: Reader, parts: Parts, policy: Policy) -> None:
    flows = [parts.flows[item.flow] for item in parts.projects.values() if item.flow in parts.flows]
    roles = {
        rule.job
        for flow in flows
        for subject in flow.subjects.values()
        for stage in subject.stages.values()
        for rule in stage.rules
        if rule.do is ActionKind.START_AGENT
    }
    for role in sorted(roles):
        cells = policy.defaults.get(role, policy.defaults[ANY_ROLE]).values()
        if not any(
            cell.provider in parts.providers and cell.model in parts.providers[cell.provider].models
            for cell in cells
        ):
            _warn_policy(
                root,
                ("defaults",),
                f"no cell for the role {role} names a configured provider and model, so its work takes "
                "the first model a provider lists",
            )
