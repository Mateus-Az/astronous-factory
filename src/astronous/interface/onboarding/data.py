"""Loads the catalog: one YAML per stack, one for signals, one for known agent programs. A new stack is a new file."""

from pathlib import Path
from typing import Any

import yaml

from astronous.interface.onboarding.errors import OnboardingError
from astronous.interface.onboarding.model import (
    Aggregate,
    Candidate,
    Catalog,
    GateHints,
    Manager,
    Rule,
    Signals,
    Stack,
)

DATA = Path(__file__).with_name("data")
MAX_BYTES = 256 * 1024


def load_catalog(extra_stacks: Path | None = None) -> Catalog:
    """Read the packaged catalog, then the stacks in `extra_stacks`; a stack with the same name replaces the packaged one.

    Raises:
        OnboardingError: A file is unreadable or does not follow the stack format; the message names the file and the key.
    """
    stacks = {stack.name: stack for stack in _stacks(DATA / "stacks")}
    if extra_stacks is not None:
        stacks.update({stack.name: stack for stack in _stacks(extra_stacks)})
    ordered = tuple(sorted(stacks.values(), key=lambda stack: stack.name))
    programs = _read(DATA / "agents.yaml").get("programs", [])
    return Catalog(ordered, _signals(_read(DATA / "signals.yaml")), tuple(str(name) for name in programs))


def _stacks(folder: Path) -> list[Stack]:
    if not folder.is_dir():
        raise OnboardingError(
            f"{folder} is not a folder of stack files; give the folder that holds the .yaml files"
        )
    return [_stack(path, _read(path)) for path in sorted(folder.glob("*.yaml"))]


def _read(path: Path) -> dict[str, Any]:
    try:
        if path.stat().st_size > MAX_BYTES:
            raise OnboardingError(
                f"{path} is larger than {MAX_BYTES} bytes; split it or remove what is not data"
            )
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as error:
        raise OnboardingError(f"{path} cannot be read as YAML: {error}") from error
    if not isinstance(loaded, dict):
        raise OnboardingError(f"{path} must hold a mapping of keys")
    return loaded


def _stack(path: Path, raw: dict[str, Any]) -> Stack:
    try:
        return _build_stack(raw)
    except (KeyError, TypeError, ValueError) as error:
        raise OnboardingError(
            f"{path.name}: wrong or missing key {error}; compare it with a packaged stack file"
        ) from error


def _build_stack(raw: dict[str, Any]) -> Stack:
    gate = raw.get("gate", {})
    return Stack(
        name=_name(raw["name"]),
        label=str(raw["label"]),
        markers=_strings(raw["markers"]),
        extensions=_strings(raw.get("extensions", [])),
        managers=tuple(_manager(item) for item in raw.get("managers", [])),
        default_manager=raw.get("default_manager"),
        default_dir_args=_strings(raw.get("default_dir_args", [])),
        aggregates=tuple(Aggregate(str(a["file"]), str(a["contains"])) for a in raw.get("aggregates", [])),
        prepare_for_test=_strings(raw.get("prepare_for_test", [])),
        fallback=bool(raw.get("fallback", False)),
        gate=GateHints(
            int(gate.get("cpu", 2)), int(gate.get("memory_gb", 2)), int(gate.get("timeout_minutes", 20))
        ),
        note=raw.get("note"),
        commands={
            kind: tuple(_candidate(c) for c in items) for kind, items in raw.get("commands", {}).items()
        },
    )


def _name(value: object) -> str:
    text = str(value)
    if not text or not all(ch.isalnum() or ch in "-_" for ch in text):
        raise ValueError(f"name {text!r}")
    return text


def _strings(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise TypeError("a list of text")
    return tuple(str(item) for item in value)


def _manager(raw: dict[str, Any]) -> Manager:
    return Manager(
        str(raw["name"]), raw.get("file"), _strings(raw.get("dir_args", [])), str(raw.get("reason", ""))
    )


def _candidate(raw: dict[str, Any]) -> Candidate:
    confidence = float(raw["confidence"])
    if not 0 <= confidence <= 1:
        raise ValueError("confidence between 0 and 1")
    return Candidate(
        argv=_strings(raw["argv"]),
        reason=str(raw["reason"]),
        confidence=confidence,
        file=raw.get("file"),
        contains=raw.get("contains"),
        script=raw.get("script"),
        manager=raw.get("manager"),
        platforms=_strings(raw.get("platforms", [])),
    )


def _signals(raw: dict[str, Any]) -> Signals:
    risks = tuple(
        Rule(name, str(item["reason"]), _strings(item["paths"])) for name, item in sorted(raw["risk"].items())
    )
    return Signals(
        ignore_dirs=frozenset(_strings(raw["ignore_dirs"])),
        small_files=int(raw["size"]["small_files"]),
        medium_files=int(raw["size"]["medium_files"]),
        risks=risks,
        ci={name: _strings(paths) for name, paths in sorted(raw["ci"].items())},
        agent_instructions=_strings(raw["agent_instructions"]),
    )
