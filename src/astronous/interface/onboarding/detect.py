"""Turns the facts of a project into findings: stacks, commands, risky areas, CI and agent instructions. Pure: no file, no process."""

import json
import posixpath
from collections.abc import Iterable

from astronous.interface.onboarding.glob import matches
from astronous.interface.onboarding.model import (
    KINDS,
    Candidate,
    Catalog,
    Command,
    Component,
    Findings,
    ProjectFacts,
    Signal,
    Signals,
    Size,
    Stack,
)

MAX_DEPTH = 3
MAX_SIGNAL_PATHS = 40


def detect(facts: ProjectFacts, catalog: Catalog, target: str = "posix") -> Findings:
    """Describe the project. The same facts give the same findings, whatever order they were read in."""
    found = _component_places(facts, catalog.stacks)
    components = tuple(_component(facts, stack, directory, target) for directory, stack in found)
    return Findings(
        name=facts.root_name,
        components=components,
        languages=_languages(facts, catalog.stacks),
        signals=_signals(facts, catalog.signals),
        size=_size(facts, catalog.signals),
        repository=facts.repository,
        branch=facts.branch,
    )


def _directory_of(path: str, marker: str) -> str | None:
    if "/" in marker:
        suffix = "/" + marker
        if path == marker:
            return ""
        return path[: -len(suffix)] if path.endswith(suffix) else None
    base = posixpath.basename(path)
    return posixpath.dirname(path) if matches(marker, base) else None


def _places(facts: ProjectFacts, stack: Stack) -> set[str]:
    places: set[str] = set()
    for path in facts.files:
        for marker in stack.markers:
            directory = _directory_of(path, marker)
            if directory is not None and (directory.count("/") + 1 if directory else 0) <= MAX_DEPTH:
                places.add(directory)
    return places


def _component_places(facts: ProjectFacts, stacks: tuple[Stack, ...]) -> list[tuple[str, Stack]]:
    solid = [
        (directory, stack) for stack in stacks if not stack.fallback for directory in _places(facts, stack)
    ]
    covered = {directory for directory, _ in solid}
    spare = [
        (directory, stack)
        for stack in stacks
        if stack.fallback
        for directory in _places(facts, stack)
        if directory not in covered
    ]
    return sorted(
        (item for item in solid + spare if not _is_aggregated(facts, item, solid)),
        key=lambda item: (item[0], item[1].name),
    )


def _is_aggregated(facts: ProjectFacts, item: tuple[str, Stack], solid: list[tuple[str, Stack]]) -> bool:
    directory, stack = item
    for other, other_stack in solid:
        if (
            other_stack.name == stack.name
            and _is_inside(directory, other)
            and _declares_members(facts, other, stack)
        ):
            return True
    return False


def _is_inside(directory: str, ancestor: str) -> bool:
    if directory == ancestor:
        return False
    return ancestor == "" or directory.startswith(ancestor + "/")


def _declares_members(facts: ProjectFacts, directory: str, stack: Stack) -> bool:
    for aggregate in stack.aggregates:
        for path in _files_in(facts, directory, aggregate.file):
            if aggregate.contains in facts.texts.get(path, ""):
                return True
    return False


def _files_in(facts: ProjectFacts, directory: str, pattern: str) -> list[str]:
    prefix = directory + "/" if directory else ""
    return sorted(
        path for path in facts.files if path.startswith(prefix) and matches(pattern, path[len(prefix) :])
    )


def _component(facts: ProjectFacts, stack: Stack, directory: str, target: str) -> Component:
    manager = _manager(facts, stack, directory)
    commands = {
        kind: _command(facts, stack, directory, manager, kind, target)
        for kind in KINDS
        if kind in stack.commands
    }
    chosen = tuple(command for kind in KINDS if (command := commands.get(kind)) is not None)
    wanted = tuple(kind for kind in ("build", "lint", "test") if kind in stack.commands) or ("build", "test")
    return Component(
        stack=stack.name,
        label=stack.label,
        directory=directory or ".",
        manager=manager[0],
        commands=chosen,
        missing=tuple(kind for kind in wanted if commands.get(kind) is None),
        prepare_for_test=stack.prepare_for_test,
        gate=stack.gate,
        note=stack.note,
    )


def _manager(facts: ProjectFacts, stack: Stack, directory: str) -> tuple[str | None, tuple[str, ...]]:
    for manager in stack.managers:
        if manager.file and _files_in(facts, directory, manager.file):
            return manager.name, manager.dir_args or stack.default_dir_args
    return stack.default_manager, stack.default_dir_args


def _command(
    facts: ProjectFacts,
    stack: Stack,
    directory: str,
    manager: tuple[str | None, tuple[str, ...]],
    kind: str,
    target: str,
) -> Command | None:
    for candidate in stack.commands[kind]:
        if not _applies(facts, candidate, directory, manager[0], target):
            continue
        argv = _expand(candidate.argv, directory or ".", manager)
        if argv is not None:
            return Command(kind, argv, candidate.reason, candidate.confidence)
    return None


def _applies(
    facts: ProjectFacts, candidate: Candidate, directory: str, manager: str | None, target: str
) -> bool:
    if candidate.platforms and target not in candidate.platforms:
        return False
    if candidate.manager is not None and candidate.manager != manager:
        return False
    if candidate.file is None:
        return candidate.contains is None and candidate.script is None
    paths = _files_in(facts, directory, candidate.file)
    if candidate.contains is not None:
        return any(candidate.contains in facts.texts.get(path, "") for path in paths)
    if candidate.script is not None:
        return any(_has_script(facts.texts.get(path, ""), candidate.script) for path in paths)
    return bool(paths)


def _has_script(text: str, name: str) -> bool:
    try:
        scripts = json.loads(text).get("scripts")
    except (ValueError, AttributeError):
        return False
    return isinstance(scripts, dict) and isinstance(scripts.get(name), str)


def _expand(
    argv: tuple[str, ...], directory: str, manager: tuple[str | None, tuple[str, ...]]
) -> tuple[str, ...] | None:
    name, dir_args = manager
    result: list[str] = []
    for part in argv:
        if part == "{dir_args}":
            result.extend([] if directory == "." else (arg.replace("{dir}", directory) for arg in dir_args))
        elif "{pm}" in part:
            if name is None:
                return None
            result.append(part.replace("{pm}", name))
        else:
            result.append(part.replace("{dir}", directory))
    return tuple(result)


def _languages(facts: ProjectFacts, stacks: tuple[Stack, ...]) -> tuple[tuple[str, int], ...]:
    totals: dict[str, int] = {}
    for stack in stacks:
        count = sum(facts.extension_counts.get(extension, 0) for extension in stack.extensions)
        if count:
            totals[stack.label] = count
    return tuple(sorted(totals.items(), key=lambda item: (-item[1], item[0])))


def _signals(facts: ProjectFacts, signals: Signals) -> tuple[Signal, ...]:
    found: list[Signal] = []
    for rule in signals.risks:
        found.extend(_signal("risk", rule.name, rule.paths, rule.reason, facts))
    for name, patterns in signals.ci.items():
        found.extend(
            _signal(
                "ci",
                name,
                patterns,
                f"{name} runs checks on every change; keep the gates consistent with it",
                facts,
            )
        )
    reason = "agents read these files in the checkout; they are the project's own rules"
    found.extend(_signal("instructions", "agent-instructions", signals.agent_instructions, reason, facts))
    return tuple(found)


def _signal(kind: str, name: str, patterns: Iterable[str], reason: str, facts: ProjectFacts) -> list[Signal]:
    patterns = tuple(patterns)
    paths = sorted(path for path in facts.files if any(matches(pattern, path) for pattern in patterns))
    if not paths:
        return []
    return [Signal(kind, name, tuple(paths[:MAX_SIGNAL_PATHS]), reason)]


def _size(facts: ProjectFacts, signals: Signals) -> Size:
    count = len(facts.files)
    label = "small" if count < signals.small_files else "medium" if count < signals.medium_files else "large"
    return Size(count, facts.total_bytes, label, facts.truncated)
