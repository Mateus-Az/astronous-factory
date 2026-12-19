"""Builds the proposal from findings and answers. Pure: the same findings and answers give the same proposal."""

import re
from collections.abc import Mapping
from dataclasses import dataclass

from astronous.interface.onboarding.errors import OnboardingError
from astronous.interface.onboarding.model import KINDS, Command, Component, Findings, GateHints, Signal
from astronous.interface.onboarding.proposal import Answers, Node, Proposal, Question

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\Z")
DEFAULT_BASE = "origin/main"
MAX_AREAS = 10
ANSWER = "your answer"


@dataclass(frozen=True)
class Capacity:
    """What the machine can give a gate; the proposal never asks for more."""

    cpu: int
    memory_gb: int


def slug(text: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", text.lower()).strip("-._")
    return cleaned or "project"


def propose(findings: Findings, answers: Answers, capacity: Capacity | None = None) -> Proposal:
    """Write the configuration lines for one project and list what could not be found.

    Raises:
        OnboardingError: The name in the answers is not a valid name.
    """
    name = _project_name(findings, answers)
    steps = _steps(findings.components, answers)
    questions = _questions(findings, answers, steps)
    gates = _gates(name, steps, findings.components, capacity)
    project = _project(name, findings, answers, gates, questions)
    return Proposal(
        project=name,
        notes=_notes(findings),
        sections={"gates": tuple(gates.values()), "projects": (project,)},
        questions=questions,
        gate_names=tuple(gates),
    )


def _project_name(findings: Findings, answers: Answers) -> str:
    if answers.name is None:
        return slug(findings.name)
    if not NAME.match(answers.name):
        raise OnboardingError(f"{answers.name!r} is not a valid name; use letters, digits, '.', '_' and '-'")
    return answers.name


def _steps(components: tuple[Component, ...], answers: Answers) -> dict[str, list[tuple[str, Command]]]:
    """Per kind, the (step name, command) pairs of every component, in a fixed order."""
    overrides = answers.commands or {}
    single = len(components) == 1
    steps: dict[str, list[tuple[str, Command]]] = {kind: [] for kind in KINDS}
    for component in components:
        for command in component.commands:
            if command.kind not in overrides:
                steps[command.kind].append((_step_name(component, command.kind, single), command))
    for kind in KINDS:
        if kind in overrides:
            steps[kind] = [(kind, Command(kind, overrides[kind], ANSWER, 1.0))]
    return steps


def _step_name(component: Component, kind: str, single: bool) -> str:
    if single:
        return kind
    place = "" if component.directory == "." else "-" + component.directory.replace("/", "-")
    return f"{component.stack}{place}-{kind}"


def _questions(
    findings: Findings, answers: Answers, steps: Mapping[str, list[tuple[str, Command]]]
) -> tuple[Question, ...]:
    questions = []
    if answers.repository is None and findings.repository is None:
        questions.append(
            Question("repository", "What address does Git fetch and push this project from?", "--repository")
        )
    if not steps["test"]:
        questions.append(
            Question(
                "test", "Which command proves a change is good (tests, or the best check you have)?", "--test"
            )
        )
    return tuple(questions)


def _gates(
    name: str,
    steps: Mapping[str, list[tuple[str, Command]]],
    components: tuple[Component, ...],
    capacity: Capacity | None,
) -> dict[str, Node]:
    fast = [pair for kind in ("configure", "build", "lint") for pair in steps[kind]]
    prepare = {kind for component in components for kind in component.prepare_for_test}
    tests = [pair for kind in ("configure", "build") if kind in prepare for pair in steps[kind]] + steps[
        "test"
    ]
    gates: dict[str, Node] = {}
    if fast:
        gates[f"{name}-fast"] = _gate_node(
            f"{name}-fast", "build and lint, quick to fail", fast, components, capacity
        )
    if steps["test"]:
        gates[f"{name}-tests"] = _gate_node(
            f"{name}-tests", "tests, after what they need is built", tests, components, capacity
        )
    return gates


def _gate_node(
    name: str,
    reason: str,
    pairs: list[tuple[str, Command]],
    components: tuple[Component, ...],
    capacity: Capacity | None,
) -> Node:
    hints = [component.gate for component in components] or [GateHints()]
    cpu = max(hint.cpu for hint in hints)
    memory = max(hint.memory_gb for hint in hints)
    if capacity is not None:
        cpu, memory = min(cpu, capacity.cpu), min(memory, capacity.memory_gb)
    minutes = max(hint.timeout_minutes for hint in hints)
    steps = tuple(
        Node(step, list(command.argv), reason=command.reason, confidence=command.confidence)
        for step, command in _unique(pairs)
    )
    return Node(
        name,
        reason=reason,
        children=(
            Node("steps", children=steps),
            Node(
                "uses",
                {"cpu": cpu, "memory": f"{memory}GB"},
                reason="the largest need among the stacks found",
                confidence=0.6,
            ),
            Node(
                "timeout",
                f"{minutes}m",
                reason="the longest usual run among the stacks found",
                confidence=0.6,
            ),
        ),
    )


def _unique(pairs: list[tuple[str, Command]]) -> list[tuple[str, Command]]:
    seen: dict[str, int] = {}
    result = []
    for step, command in pairs:
        seen[step] = seen.get(step, 0) + 1
        result.append((step if seen[step] == 1 else f"{step}-{seen[step]}", command))
    return result


def _project(
    name: str,
    findings: Findings,
    answers: Answers,
    gates: Mapping[str, Node],
    questions: tuple[Question, ...],
) -> Node:
    children = []
    repository = answers.repository or findings.repository
    if repository is not None:
        reason, confidence = (
            (ANSWER, 1.0) if answers.repository else ('the remote "origin" of the checkout', 0.9)
        )
        children.append(Node("repository", repository, reason=reason, confidence=confidence))
    children.append(_base(findings, answers))
    children.append(_job_gates(name, gates, questions))
    profiles = _profiles(findings.signals)
    if profiles.children:
        children.append(profiles)
    return Node(name, children=tuple(children))


def _base(findings: Findings, answers: Answers) -> Node:
    if answers.base is not None:
        return Node("base", answers.base, reason=ANSWER, confidence=1.0)
    if findings.branch is not None:
        return Node("base", f"origin/{findings.branch}", reason="the branch checked out now", confidence=0.6)
    return Node("base", DEFAULT_BASE, reason="no branch found; the usual default", confidence=0.3)


def _job_gates(name: str, gates: Mapping[str, Node], questions: tuple[Question, ...]) -> Node:
    tests = f"{name}-tests"
    fast = f"{name}-fast" if f"{name}-fast" in gates else tests
    value = {"gate": fast, "tests": tests, "evidence": tests}
    reason = "gate runs build and lint; tests and evidence run the tests, because no pictures or reports were found"
    if fast == tests:
        reason = "no build or lint command was found, so every job runs the tests"
    return Node("gates", value, reason=reason, confidence=0.5 if questions else 0.8)


def _profiles(signals: tuple[Signal, ...]) -> Node:
    children = tuple(
        Node(signal.name, {"areas": _areas(signal.paths)}, reason=signal.reason, confidence=0.7)
        for signal in signals
        if signal.kind == "risk"
    )
    return Node("profiles", children=children)


def _areas(paths: tuple[str, ...]) -> list[str]:
    areas = {path.rpartition("/")[0] + "/**" if "/" in path else path for path in paths}
    return sorted(areas)[:MAX_AREAS]


def _notes(findings: Findings) -> tuple[str, ...]:
    notes = [
        f"Project {findings.name}: {findings.size.label}, {findings.size.files} files"
        + (" (partial scan)" if findings.size.truncated else "")
    ]
    if findings.languages:
        notes.append(
            "Languages: " + ", ".join(f"{label} ({count} files)" for label, count in findings.languages)
        )
    for component in findings.components:
        manager = f", package manager {component.manager}" if component.manager else ""
        notes.append(f"Found {component.label} in {component.directory}{manager}")
        notes.extend(f"  no {kind} command found in {component.directory}" for kind in component.missing)
        if component.note:
            notes.append(f"  {component.note}")
    notes.extend(_signal_notes(findings.signals))
    return tuple(notes)


def _signal_notes(signals: tuple[Signal, ...]) -> list[str]:
    notes = []
    for signal in signals:
        if signal.kind == "ci":
            notes.append(
                f"Continuous integration: {signal.name} ({signal.paths[0]}); keep the gates consistent with it"
            )
        elif signal.kind == "instructions":
            notes.append("Agent instructions already in the project: " + ", ".join(signal.paths[:5]))
    return notes
