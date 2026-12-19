"""Runs a task under the strongest backend of the machine, or refuses, and returns what was enforced."""

import os
import secrets
import subprocess
import time
from collections.abc import Callable, Iterable, Mapping
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import IO, BinaryIO

from astronous.common.groups import Group
from astronous.common.paths import home as factory_home
from astronous.safety.sandbox.config import Config
from astronous.safety.sandbox.disk import DiskWatch
from astronous.safety.sandbox.environment import allowed_environment
from astronous.safety.sandbox.errors import SandboxError, UnavailableError
from astronous.safety.sandbox.gate import Gate
from astronous.safety.sandbox.grants import Grants, Refusals, resolve_grants
from astronous.safety.sandbox.hosts import parse_host
from astronous.safety.sandbox.machine import Finding, inspect, run_folder
from astronous.safety.sandbox.model import (
    Backend,
    Evidence,
    Level,
    Plan,
    Protection,
    Role,
    Stop,
    Task,
    level_of,
)
from astronous.safety.sandbox.supervise import Finished, supervise
from astronous.safety.sandbox.system import JobWatch, base_environment, end_group, unavailable_hint


@dataclass(frozen=True)
class Streams:
    """Where the command reads from and writes to. Nothing is read by default."""

    output: BinaryIO
    errors: BinaryIO
    source: int | IO[bytes] = subprocess.DEVNULL


class Sandbox:
    """One per process is enough; runs may happen in parallel threads."""

    def __init__(
        self,
        config: Config,
        caller: Mapping[str, str] = os.environ,
        findings: Iterable[Finding] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._config = config
        self._caller = caller
        self._clock = clock
        self._findings = inspect(config, caller) if findings is None else findings
        self._chosen: Backend | None = None

    def backend(self, minimum: Level = Level.PLAIN) -> Backend:
        """Return the strongest backend that works here.

        Raises:
            UnavailableError: It stays below `minimum` or below the configured one. The higher of the two counts.
        """
        required = max(minimum, self._config.minimum)
        problems = []
        if self._chosen is None:
            for finding in self._findings:
                if finding.backend:
                    self._chosen = finding.backend
                    break
                problems.append(f"{finding.name}: {finding.problem}")
        if self._chosen is None or level_of(self._chosen.protections) < required:
            best = level_of(self._chosen.protections).label if self._chosen else "none"
            raise UnavailableError(
                f"level {required.label} is required and this machine offers {best}; "
                f"{unavailable_hint()} ({'; '.join(problems) or 'no other backend is allowed'})"
            )
        return self._chosen

    def run(self, task: Task, streams: Streams, minimum: Level = Level.PLAIN) -> Evidence:
        """Run the command to its end and end everything it started. It blocks the calling thread.

        Raises:
            UnavailableError: No backend reaches the required level.
            SandboxError: The task asks for something that is never granted, or the command cannot start.
        """
        role = self._role(task)
        refusals = Refusals(
            self._config.hidden, (Path("/"), Path.home(), factory_home(self._caller).absolute())
        )
        grants = resolve_grants(task, role, refusals)
        hosts = tuple(sorted({*role.hosts, *task.hosts}))
        for host in hosts:
            parse_host(host)
        backend = self.backend(minimum)
        with run_folder() as folder:
            closed = Protection.NETWORK in backend.protections
            gate = Gate(folder / "gate", hosts) if hosts and closed else None
            plan = Plan(
                run_id=secrets.token_hex(8),
                folder=folder,
                command=task.command,
                workspace=grants.workspace,
                mounts=grants.mounts,
                environment=allowed_environment(self._caller, self._config.environment, task.environment),
                limits=role.limits,
                gate=gate.path if gate else None,
            )
            started = self._clock()
            with gate or nullcontext():
                finished, code = self._execute(backend, plan, streams)
            return _evidence(
                Record(task, role, backend, max(minimum, self._config.minimum), grants, plan, hosts),
                finished,
                code,
                self._clock() - started,
                gate.refused if gate else (),
            )

    def _role(self, task: Task) -> Role:
        role = self._config.roles.get(task.role)
        if role is None:
            raise SandboxError(f"unknown role {task.role!r}; known: {', '.join(sorted(self._config.roles))}")
        if not task.command:
            raise SandboxError("there is no command to run")
        return role

    def _execute(self, backend: Backend, plan: Plan, streams: Streams) -> tuple[Finished, int]:
        disk = DiskWatch((mount.source for mount in plan.mounts if mount.writable), plan.limits, self._clock)
        launch = backend.launch(plan)
        process: Group | None = None
        job: JobWatch | None = None
        stopped = None
        try:
            try:
                process = _start(launch.argv, launch.environment, plan.workspace, streams.source)
            except OSError as error:
                if launch.argv == plan.command:
                    streams.errors.write(
                        f"sandbox: cannot start {plan.command[0]}: {error.strerror or error}\n".encode()
                    )
                    streams.errors.flush()
                    return Finished(None, 0), 127
                raise SandboxError(f"cannot start the command: {error}") from error
            except ValueError as error:
                raise SandboxError(f"cannot start the command: {error}") from error
            job = JobWatch(process, launch.job_limits)
            assert process.stdout and process.stderr
            pipes = {process.stdout: streams.output, process.stderr: streams.errors}
            with process.stdout, process.stderr:
                finished = supervise(process, pipes, plan.limits, disk, self._clock, job)
        finally:
            if process:
                end_group(process)
            if job:
                job.close()
            stopped = backend.end(plan)
        return Finished(finished.stopped or stopped, finished.output_dropped), process.returncode


def _start(
    argv: tuple[str, ...], environment: Mapping[str, str], folder: Path, source: int | IO[bytes]
) -> Group:
    return Group(
        argv,
        env=base_environment(environment),
        cwd=folder,
        stdin=source,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


@dataclass(frozen=True)
class Record:
    """Everything that was decided before the command started."""

    task: Task
    role: Role
    backend: Backend
    minimum: Level
    grants: Grants
    plan: Plan
    hosts: tuple[str, ...]


def _evidence(
    record: Record, finished: Finished, code: int, seconds: float, refused: tuple[str, ...]
) -> Evidence:
    protections = record.backend.protections
    mounts = record.plan.mounts
    stopped: Stop | None = finished.stopped
    return Evidence(
        run_id=record.plan.run_id,
        role=record.task.role,
        backend=record.backend.name,
        level=level_of(protections).label,
        minimum=record.minimum.label,
        protections=tuple(sorted(protections)),
        not_protected=tuple(sorted(set(Protection) - protections)),
        workspace=str(record.grants.workspace),
        readable=tuple(str(mount.target) for mount in mounts if not mount.writable),
        writable=tuple(str(mount.target) for mount in mounts if mount.writable),
        hosts=record.hosts,
        refused_hosts=refused,
        environment=tuple(record.plan.environment),
        limits=record.plan.limits,
        exit_code=code if code >= 0 else 128 - code,
        stopped=stopped,
        seconds=round(seconds, 3),
        output_dropped=finished.output_dropped,
        protected_created=tuple(str(path) for path in record.grants.watched if os.path.lexists(path)),
    )
