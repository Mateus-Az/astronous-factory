"""Runs one agent as its declaration says, and reads its events. Knows no provider by name."""

from collections.abc import Mapping
from pathlib import Path

from astronous.adapters.contract import Handle, Observation
from astronous.adapters.environment import allowed, wrapped
from astronous.adapters.events import cause_of_end, fold, read_events, with_exit
from astronous.adapters.model import AdapterDefinition, Assignment, InputMode, render
from astronous.adapters.output import OutputReader
from astronous.adapters.process import Launch, attach, launch

_PROCESS = "process"
_KILLED = (137, None)


class AgentAdapter:
    def __init__(self, definition: AdapterDefinition, environ: Mapping[str, str]) -> None:
        self._definition = definition
        self._environ = allowed(environ)

    @property
    def silence_s(self) -> float | None:
        return self._definition.silence_s

    @property
    def first_output_s(self) -> float | None:
        return self._definition.first_output_s

    def start(self, assignment: Assignment, folder: Path) -> Handle:
        input_file = folder / "input.txt"
        values = _values(assignment) | {"input_file": str(input_file)}
        arguments = self._arguments(assignment, values)
        own = {name: render((text,), values)[0] for name, text in self._definition.environment.items()}
        stdin = None
        if self._definition.input is InputMode.STDIN:
            stdin = assignment.input
        elif self._definition.input is InputMode.FILE:
            input_file.write_text(assignment.input, encoding="utf-8", newline="\n")
        environment = {**self._environ, **own, **assignment.environment}
        process = launch(Launch(arguments, assignment.directory, environment, stdin), folder / _PROCESS)
        return Handle(process, OutputReader(process.output))

    def attach(self, folder: Path) -> Handle | None:
        process = attach(folder / _PROCESS)
        return Handle(process, OutputReader(process.output)) if process else None

    def observe(self, handle: Handle) -> Observation:
        # Asked before reading: what is written between the two lines is then read by the next call.
        running = handle.process.is_running
        lines = handle.reader.new_lines() if running else handle.reader.last_lines()
        if self._definition.has_events:
            for event in read_events(lines):
                handle.signals = fold(self._definition, handle.signals, event)
        if running:
            return Observation(
                True,
                handle.process.output_size(),
                session=handle.signals.session,
                quota=handle.signals.quota,
            )
        return self._ending(handle)

    def stop(self, handle: Handle) -> None:
        handle.process.stop()

    def _arguments(self, assignment: Assignment, values: Mapping[str, str]) -> tuple[str, ...]:
        resumes = bool(assignment.session and self._definition.resume)
        command = render(self._definition.resume if resumes else self._definition.start, values)
        if self._definition.input is InputMode.ARGUMENT:
            command += (assignment.input,)
        return wrapped(command, assignment)

    def _ending(self, handle: Handle) -> Observation:
        exit_code = handle.process.exit_code()
        signals = with_exit(self._definition, handle.signals, exit_code, handle.process.error_tail())
        return Observation(
            running=False,
            activity=handle.process.output_size(),
            cause=cause_of_end(self._definition, signals, exit_code),
            exit_code=exit_code,
            was_killed=exit_code in _KILLED,
            session=signals.session,
            pause=signals.pause,
            usage=signals.usage,
            quota=signals.quota,
        )


def _values(assignment: Assignment) -> dict[str, str]:
    return {
        "model": assignment.model,
        "effort": assignment.effort,
        "session": assignment.session,
        "account_home": assignment.account_home,
    }
