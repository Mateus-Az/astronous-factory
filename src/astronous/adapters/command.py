"""The built-in adapter: runs the declared steps of a gate, once for each variant they name, as one piece of work."""

import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from astronous.adapters import steps
from astronous.adapters.contract import Handle, Observation, StepResult
from astronous.adapters.environment import allowed, wrapped
from astronous.adapters.events import Cause, read_events
from astronous.adapters.model import Assignment, Step, render
from astronous.adapters.output import OutputReader
from astronous.adapters.process import Launch, attach, launch
from astronous.common.files import write_json

COMMAND = "command"
"""Name of this adapter in a job."""
_PROCESS = "process"
_VARIANT = "{variant}"
_CAUSES: dict[int | None, Cause] = {0: Cause.OK, steps.FAILED: Cause.EXIT, steps.NOT_LAUNCHED: Cause.LAUNCH}
_KILLED = (137, -9, None)


class CommandAdapter:
    silence_s: float | None = None
    """A build may be quiet for long; only its time limit applies."""
    first_output_s: float | None = None

    def __init__(self, environ: Mapping[str, str]) -> None:
        self._environ = allowed(environ)

    def start(self, assignment: Assignment, folder: Path) -> Handle:
        write_json(folder / steps.PLAN, plan(assignment.steps, assignment.variants))
        runner = (sys.executable, "-I", steps.__file__, str(folder))
        environment = {**self._environ, **assignment.environment}
        request = Launch(wrapped(runner, assignment), assignment.directory, environment)
        process = launch(request, folder / _PROCESS)
        return Handle(process, OutputReader(process.output))

    def attach(self, folder: Path) -> Handle | None:
        process = attach(folder / _PROCESS)
        return Handle(process, OutputReader(process.output)) if process else None

    def observe(self, handle: Handle) -> Observation:
        if handle.process.is_running:
            return Observation(True, handle.process.output_size())
        exit_code = handle.process.exit_code()
        results = _results(handle.process.folder.parent / steps.RESULTS)
        codes = [exit_code, *(result.exit_code for result in results if result.status == "failed")]
        return Observation(
            running=False,
            activity=handle.process.output_size(),
            cause=_CAUSES.get(exit_code, Cause.CRASH),
            exit_code=exit_code,
            was_killed=any(code in _KILLED for code in codes),
            steps=results,
        )

    def stop(self, handle: Handle) -> None:
        handle.process.stop()


def plan(declared: tuple[Step, ...], variants: tuple[str, ...]) -> list[dict[str, Any]]:
    """List every command to run, in order. A step that does not name the variant runs once for all of them."""
    items = []
    for order, step in enumerate(declared):
        names_variant = any(_VARIANT in argument for argument in step.command)
        for variant in variants if names_variant else ("",):
            command = render(step.command, {"variant": variant})
            items.append({"order": order, "name": step.name, "variant": variant, "command": list(command)})
    return items


def _results(path: Path) -> tuple[StepResult, ...]:
    if not path.exists():
        return ()
    return tuple(StepResult(**event) for event in read_events(path.read_text(encoding="utf-8").splitlines()))
