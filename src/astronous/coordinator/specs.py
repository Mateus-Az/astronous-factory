"""What a worker needs to do a job, as one JSON value. Pure: configuration and records in, specification out.

A worker reads nothing else from the configuration, so a job keeps its meaning after a reload.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from astronous.config.model import Configuration, Gate, Project
from astronous.coordinator.rows import SubjectRow
from astronous.coordinator.slices import PLANNER
from astronous.engine.actions import Action, ActionKind
from astronous.engine.flow import Flow

_KINDS = {ActionKind.START_AGENT: "agent", ActionKind.MERGE: "merge", ActionKind.CLEAN_UP: "clean_up"}
_RUN_KINDS = {"assemble": "assemble", "isolate": "isolate"}
"""Jobs of `run` with a meaning of their own; every other one runs the steps of a gate."""
_LOOKS = {"gate": "precheck", "evidence": "visual_check"}
"""Jobs whose worker also applies the rules of a module, when the factory declares them."""
_ASSEMBLY_RULES = ("union_files", "unique_declarations")
DEFAULT_TIMEOUT_S = 3600.0


@dataclass(frozen=True)
class Assignment:
    """One ordered job, and what is known about its subject at this moment."""

    action: Action
    subject: SubjectRow | None
    """None for something watched, such as a machine."""
    project: Project
    flow: Flow
    base_commit: str
    session: str = ""
    briefing: Mapping[str, Any] = field(default_factory=dict)
    """What its agent should know besides the request; it replaces what the request says under the same name."""


def build_spec(configuration: Configuration, assignment: Assignment) -> dict[str, Any]:
    action, project = assignment.action, assignment.project
    arguments = action.arguments
    job, item = str(arguments.get("job", "")), str(arguments.get("item", ""))
    kind = _KINDS.get(action.kind) or _RUN_KINDS.get(job, "command")
    gate = find_gate(configuration, project, job)
    spec: dict[str, Any] = {
        "kind": kind,
        "job": job,
        "item": item,
        "project": project.name,
        "subject": action.subject,
        "uses": _amounts(arguments.get("uses")),
        "timeout_s": _timeout(assignment, gate if kind == "command" else None),
        "workspace": _workspace(assignment, kind),
        "input": _input(assignment),
        "members": [dict(member) for member in assignment.subject.members] if assignment.subject else [],
    }
    if kind == "agent":
        spec |= _agent(configuration, assignment, item)
    if kind in ("command", "isolate") and gate:
        offer = arguments.get("offer")
        machine = str(offer.get("pool_machine", "")) if isinstance(offer, Mapping) else ""
        spec |= _steps(gate, machine)
    if (module := _LOOKS.get(job)) and module in configuration.rules:
        spec[module] = configuration.rules[module]
    if kind == "assemble":
        rules = configuration.rules.get("merge_train", {})
        spec["rules"] = {name: rules[name] for name in _ASSEMBLY_RULES if name in rules}
    if job == PLANNER:
        spec["rules"] = configuration.rules.get("decomposer")
    if kind == "clean_up":
        spec["target"] = job
    return spec


def find_gate(configuration: Configuration, project: Project, job: str) -> Gate | None:
    """Return the gate behind a job; finding a culprit repeats the tests, so it needs what they need."""
    return configuration.gates.get(project.gates.get("tests" if job == "isolate" else job, ""))


def _agent(configuration: Configuration, assignment: Assignment, item: str) -> dict[str, Any]:
    offer = assignment.action.arguments["offer"]
    assert isinstance(offer, Mapping)
    provider = configuration.providers[str(offer["provider"])]
    return {
        "role": item or assignment.action.arguments["job"],
        # Only the agent that builds may change files; a reviewer that could would approve its own edit.
        "access": "read" if item or assignment.action.arguments["job"] == PLANNER else "write",
        "adapter": provider.adapter,
        "provider": provider.name,
        "account": offer["account"],
        "model": offer["model"],
        "effort": offer["effort"],
        "session": assignment.session,
    }


def _steps(gate: Gate, pool_machine: str) -> dict[str, Any]:
    def complete(argument: str) -> str:
        return argument.replace("{machine}", pool_machine) if pool_machine else argument

    return {
        "steps": [{"name": step.name, "command": [*map(complete, step.command)]} for step in gate.steps],
        "variants": list(gate.variants),
        "files": gate.files,
        "unavailable": list(gate.unavailable),
        **({"ran": gate.ran} if gate.ran else {}),
        **({"pool_machine": pool_machine} if pool_machine else {}),
    }


def _workspace(assignment: Assignment, kind: str) -> dict[str, Any]:
    """Say where the code is: a merge names the target branch, everything else the branch of its own work."""
    subject, project = assignment.subject, assignment.project
    commit = subject.commit if subject else ""
    built_on = str(subject.record.get("base", "")) if subject else ""
    is_on_base = kind in _RUN_KINDS
    return {
        "repository": project.repository,
        "base": project.base,
        "start_commit": assignment.base_commit if is_on_base else commit or assignment.base_commit,
        "branch": project.base.partition("/")[2]
        if kind == "merge"
        else f"astronous/{assignment.action.subject.partition('/')[2]}",
        # A merge compares with the base the batch was tested on, not with the newest one.
        "expected_base": built_on if kind == "merge" else assignment.base_commit,
    }


def _input(assignment: Assignment) -> dict[str, Any]:
    subject = assignment.subject
    if subject is None or not subject.plan:
        return {}
    plan = subject.plan
    return {
        "title": subject.state.get("title", ""),
        "text": plan.get("text", ""),
        "done_when": plan.get("done_when", ""),
        "areas": list(subject.state["areas"]),
        "risk": subject.state.get("risk", ""),
        "round": subject.round,
        "findings": list(subject.record.get("feedback", ())),
        **({"attachments": plan["attachments"]} if "attachments" in plan else {}),
        **assignment.briefing,
    }


def _timeout(assignment: Assignment, gate: Gate | None) -> float:
    if gate:
        return gate.timeout
    action, subject = assignment.action, assignment.subject
    if subject is None:
        return DEFAULT_TIMEOUT_S
    stages = assignment.flow.subjects[subject.kind].stages
    return stages[action.to or subject.stage].deadline or DEFAULT_TIMEOUT_S


def _amounts(uses: object) -> dict[str, int]:
    """Turn the pools of an offer back into what the job takes from its machine."""
    if not isinstance(uses, Mapping):
        return {}
    return {name.partition("/")[2]: count for name, count in uses.items() if name.startswith("machine:")}
