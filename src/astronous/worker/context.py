"""What every kind of job receives, and the one way to run a process for it: start once, or attach, then watch."""

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from astronous.adapters import (
    Adapter,
    AgentAdapter,
    Assignment,
    CommandAdapter,
    Observation,
)
from astronous.common.clock import Clock
from astronous.common.errors import AdapterError
from astronous.knowledge.rulebook import OwnerRules
from astronous.observability.output_digest import Settings as DigestSettings
from astronous.quality.findings import Settler
from astronous.quality.roles import RolesConfig
from astronous.safety.secrets_gate import Gate
from astronous.worker.copies import Copies, Place, Wanted
from astronous.worker.folders import JobFolder, JobFolders, SessionTrees
from astronous.worker.model import Job, MachineSettings
from astronous.worker.quota import QuotaBoard
from astronous.worker.supervise import Limits, StopSignal, Watch, supervise
from astronous.worker.workspace import Repositories, Repository


def no_attachments(sha256: str) -> bytes:
    raise AdapterError("this worker cannot fetch attachments")


def no_evidence(sha256: str) -> bytes:
    raise AdapterError("this worker cannot fetch evidence")


class StoppedError(AdapterError):
    """The job was told to end before it had started anything."""


@dataclass(frozen=True)
class Tools:
    """What all jobs of this machine share."""

    home: Path
    repositories: Repositories
    folders: JobFolders
    copies: Copies
    sessions: SessionTrees
    roles: RolesConfig
    gate: Gate
    digest: DigestSettings
    owner: OwnerRules
    settler: Settler
    quota: QuotaBoard
    clock: Clock
    """Counts sleep; see `lease.boot_clock`."""
    wall_clock: Clock
    fetch_attachment: Callable[[str], bytes] = no_attachments
    """Content of a file attached to a request, by its SHA-256."""
    fetch_evidence: Callable[[str], bytes] = no_evidence
    """Content of a file of evidence, by its SHA-256."""


@dataclass(frozen=True)
class JobContext:
    job: Job
    folder: JobFolder
    settings: MachineSettings
    tools: Tools
    stop: StopSignal
    await_lease: Callable[[StopSignal], None]
    """Blocks until this machine holds its lease. Raises StoppedError when the job must not start."""

    @property
    def path(self) -> Path:
        return self.folder.path

    @property
    def repository(self) -> Repository:
        return self.tools.repositories.get(self.job.place.repository)

    def check_out(self, commit: str, tree: Path, *, has_work: bool = False) -> Place:
        """Put the project at `commit` in `tree`, which is inside the folder of this job."""
        job = self.job
        wanted = Wanted(job.project, commit, job.place.expected_base, self.path, tree, has_work)
        return self.tools.copies.check_out(wanted, self.repository, self.stop.wait)

    def require_lease(self) -> None:
        """Make sure, right before an effect, that the job still belongs to this machine."""
        self.await_lease(self.stop)
        if self.stop.is_set():
            raise StoppedError(f"stopped before it started: {self.stop.reason}")

    def adapter(self, environ: Mapping[str, str] = os.environ) -> Adapter:
        if self.job.kind != "agent":
            return CommandAdapter(environ)
        definition = self.settings.adapters.get(self.job.adapter)
        if definition is None:
            raise AdapterError(f"this machine was not told about the adapter {self.job.adapter!r}")
        return AgentAdapter(definition, environ)


def run(
    context: JobContext,
    folder: Path,
    prepare: Callable[[], Assignment],
    on_session: Callable[[str], None] = lambda session: None,
) -> Observation:
    """Run one process in `folder`. After a worker restart the process is found again, never started twice.

    Raises:
        AdapterError: It could not start.
    """
    adapter, marker = context.adapter(), folder / "started"
    if marker.exists():
        handle = adapter.attach(folder)
        if handle is None:
            raise AdapterError("the worker ended while it started this work, and the work never began")
    else:
        assignment = prepare()
        context.require_lease()
        marker.touch()
        handle = adapter.start(assignment, folder)
    limits = Limits(
        deadline=context.folder.begun_at(context.tools.clock) + context.job.timeout_s,
        silence_s=adapter.silence_s,
        first_output_s=adapter.first_output_s,
        memory_is_limited=bool(context.settings.wrap and context.job.uses.get("memory")),
    )
    try:
        tools, account = context.tools, context.job.account
        watch = Watch(
            limits,
            context.stop,
            tools.clock,
            on_session=on_session,
            on_quota=lambda readings: tools.quota.add(account, readings, tools.clock()),
        )
        return supervise(adapter, handle, watch)
    finally:
        handle.process.close()
