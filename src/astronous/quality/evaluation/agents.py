"""The port to an agent, and the two agents shipped: an outside program, and a script for tests and demos."""

import hashlib
import json
import math
import os
import re
import sys
import threading
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from astronous.quality.evaluation import process
from astronous.quality.evaluation.model import AgentAnswer, Decision, Ending, Solution, Task
from astronous.quality.evaluation.trees import remove
from astronous.quality.programs import visible_variables

MAX_TEXT = 20_000
MAX_PARTS = 100
_MAX_FALSE_STARTS = 100
_TAIL = 32_000
_OBJECT_START = re.compile(r'\{\s*"')
_PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")


class Agent(Protocol):
    """Works on the request inside `task.folder` and says what it did. It must obey its own time limit."""

    def run(self, task: Task, stop: threading.Event) -> AgentAnswer: ...


@dataclass(frozen=True)
class CommandAgent:
    """Runs a program that reads the request from standard input and ends with one JSON answer."""

    command: tuple[str, ...]
    settings: Mapping[str, str] = field(default_factory=dict)
    environment: Mapping[str, str] = field(default_factory=dict)
    pass_environment: tuple[str, ...] = ()
    folder: Path = Path()
    """Where the campaign file is, for `{folder}` in the command."""
    timeout_s: float = 1800.0
    text_field: str = ""
    """Where a program that wraps its answer in its own JSON puts the text, such as `result`."""
    cost_field: str = "cost"
    unavailable_exit: tuple[int, ...] = ()

    def run(self, task: Task, stop: threading.Event) -> AgentAnswer:
        values = {**self.settings, "folder": str(self.folder), "python": sys.executable}
        ended = process.run(
            process.Program(
                argv=fill(self.command, values),
                folder=task.folder,
                environment=environment(self.pass_environment) | dict(self.environment),
                timeout_s=self.timeout_s,
                input=task.request,
                stop=stop,
            )
        )
        return read_answer(ended, self)


@dataclass(frozen=True)
class ScriptedAgent:
    """Applies the known solutions of a case: `success` is the share of repetitions that get a good one.

    The choice is a hash of the seed, the case and the repetition, so a campaign repeats exactly.
    """

    success: float
    cost: float = 0.0
    seed: str = ""

    def run(self, task: Task, stop: threading.Event) -> AgentAnswer:
        point = _point(f"{self.seed}/{task.case.name}/{task.repetition}")
        options = [item for item in task.case.solutions if item.good == (point < self.success)]
        if not options:
            return AgentAnswer(Ending.CRASHED, cost=self.cost, detail="the case has no solution to apply")
        return apply_solution(options[task.repetition % len(options)], task.folder, self.cost)


def apply_solution(solution: Solution, folder: Path, cost: float = 0.0) -> AgentAnswer:
    """Write a known solution into a workspace, as an agent would."""
    solution.tree.place(folder)
    for path in solution.deleted:
        remove(folder / path)
    return AgentAnswer(Ending.FINISHED, solution.decision, solution.text, solution.parts, cost)


def environment(names: tuple[str, ...]) -> dict[str, str]:
    """Return the named variables and those of the system, so a result never depends on one nobody declared."""
    return visible_variables(names, os.environ)


def fill(command: tuple[str, ...], values: Mapping[str, str]) -> tuple[str, ...]:
    """Replace known placeholders once; other text in braces stays, so an argument may hold JSON."""
    return tuple(_PLACEHOLDER.sub(lambda m: values.get(m[1], m[0]), argument) for argument in command)


def placeholders(command: tuple[str, ...]) -> set[str]:
    return {name for argument in command for name in _PLACEHOLDER.findall(argument)}


def read_answer(ended: process.Finished, agent: CommandAgent) -> AgentAnswer:
    """Turn the end of a program into an answer. Missing pieces stay empty; they are never guessed."""
    objects = json_objects(ended.output)
    cost = next(
        (
            found
            for found in (_cost(value, agent.cost_field) for value in reversed(objects))
            if found is not None
        ),
        None,
    )
    if ended.returncode in agent.unavailable_exit:
        return AgentAnswer(Ending.UNAVAILABLE, cost=cost, detail=ended.error_output[-500:])
    if ended.limit:
        return AgentAnswer(Ending.TIMED_OUT, cost=cost, detail=f"the agent {ended.limit}")
    if ended.returncode:
        detail = f"exit {ended.returncode}: {ended.error_output.strip()[-500:]}"
        return AgentAnswer(Ending.CRASHED, cost=cost, detail=detail)
    if agent.text_field:
        texts = [_member(value, agent.text_field) for value in objects]
        objects = json_objects(next((text for text in reversed(texts) if isinstance(text, str)), ""))
    answer = next((value for value in reversed(objects) if value.get("decision") in tuple(Decision)), {})
    parts = answer.get("parts")
    return AgentAnswer(
        Ending.FINISHED,
        decision=str(answer.get("decision", "")),
        text=str(answer.get("text", ""))[:MAX_TEXT],
        parts=tuple(str(part)[:MAX_TEXT] for part in parts[:MAX_PARTS]) if isinstance(parts, list) else (),
        cost=cost,
        detail="" if answer else "no JSON object with a known decision in the output",
    )


def json_objects(text: str) -> list[dict[str, Any]]:
    """Return the JSON objects in a text that may also hold prose, in order.

    Text full of broken objects would take minutes, so after many of them only its end is read.
    """
    found, is_complete = _scan(text, _MAX_FALSE_STARTS)
    return found if is_complete else found + _scan(text[-_TAIL:], _TAIL)[0]


def _scan(text: str, allowed_false_starts: int) -> tuple[list[dict[str, Any]], bool]:
    decoder = json.JSONDecoder()
    found: list[dict[str, Any]] = []
    start = _OBJECT_START.search(text)
    while start:
        try:
            value, end = decoder.raw_decode(text, start.start())
            found.append(value)
        except (ValueError, RecursionError):
            end = start.start() + 1
            allowed_false_starts -= 1
            if allowed_false_starts <= 0:
                return found, False
        start = _OBJECT_START.search(text, end)
    return found, True


def _member(value: Any, path: str) -> Any:
    for name in path.split("."):
        value = value.get(name) if isinstance(value, dict) else None
    return value


def _cost(value: Any, path: str) -> float | None:
    cost = _member(value, path)
    if isinstance(cost, bool) or not isinstance(cost, int | float) or not math.isfinite(cost) or cost < 0:
        return None
    return float(cost)


def _point(text: str) -> float:
    return int.from_bytes(hashlib.sha256(text.encode()).digest()[:8]) / 2**64
