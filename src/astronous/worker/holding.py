"""The jobs this machine holds, one thread each, from the moment they are received until their result is in the spool."""

import logging
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from astronous.adapters import Cause
from astronous.common.errors import AdapterError
from astronous.worker.context import JobContext, StoppedError, Tools
from astronous.worker.facts import WatchedAgent
from astronous.worker.folders import JobFolder
from astronous.worker.jobs import perform
from astronous.worker.model import Job, MachineSettings, Outcome, failed
from astronous.worker.spool import Spool
from astronous.worker.supervise import AbandonedError, StopSignal

LOG = logging.getLogger(__name__)
_LEASE_POLL_S = 0.2
_STORE_RETRY_S = 5.0


@dataclass
class _Held:
    folder: JobFolder
    stop: StopSignal = field(default_factory=StopSignal)
    confirmed: threading.Event = field(default_factory=threading.Event)
    """Set once the coordinator said that this job belongs to this machine."""
    thread: threading.Thread | None = None

    @property
    def key(self) -> str:
        return str(self.folder.claimed["key"])

    @property
    def spec(self) -> Mapping[str, Any]:
        spec = self.folder.claimed.get("spec")
        return spec if isinstance(spec, Mapping) else {}


@dataclass(frozen=True)
class Ended:
    """What the rest of the worker learns when a job ends."""

    kind: str
    account: str
    outcome: Outcome


class HeldJobs:
    def __init__(
        self,
        tools: Tools,
        spool: Spool,
        lease_is_held: Callable[[], bool],
        on_end: Callable[[Ended], None],
    ) -> None:
        self._tools = tools
        self._spool = spool
        self._lease_is_held = lease_is_held
        self._on_end = on_end
        self._held: dict[str, _Held] = {}
        self._lock = threading.Lock()

    def start(self, folder: JobFolder, settings: MachineSettings) -> None:
        """Begin or go on with a job. Nothing new is started before `confirm` and a live lease."""
        held = _Held(folder)
        held.thread = threading.Thread(
            target=self._work, args=(held, settings), name=f"job-{folder.path.name[:8]}", daemon=True
        )
        with self._lock:
            self._held[folder.token] = held
        held.thread.start()

    def confirm(self, keys: frozenset[str]) -> None:
        for held in self._all():
            if held.key in keys:
                held.confirmed.set()

    def stop(self, token: str, reason: str) -> None:
        for held in self._all():
            if held.folder.token == token:
                held.stop.request(reason)

    def stop_except(self, keys: frozenset[str], reason: str) -> None:
        for held in self._all():
            if held.key not in keys:
                held.stop.request(reason)

    def abandon(self, wait_s: float) -> None:
        """Stop watching and leave the processes running for the next worker."""
        for held in self._all():
            held.stop.abandon()
        self.wait(wait_s)

    def wait(self, seconds: float) -> None:
        """Wait until the jobs held now ended, at most `seconds` for each."""
        for held in self._all():
            if held.thread is not None:
                held.thread.join(seconds)

    def has(self, token: str) -> bool:
        with self._lock:
            return token in self._held

    def holding(self) -> list[dict[str, str]]:
        return [{"key": held.key, "token": held.folder.token} for held in self._all()]

    def uses(self) -> list[Mapping[str, float]]:
        return [held.spec.get("uses") or {} for held in self._all()]

    def folder_of(self, key: str) -> JobFolder | None:
        return next((held.folder for held in self._all() if held.key == key), None)

    def watched_agents(self) -> list[WatchedAgent]:
        """Return the agents that may write and already have a tree."""
        return [
            WatchedAgent(held.folder.subject, held.key, (held.folder.path / "tree").resolve())
            for held in self._all()
            if held.spec.get("access") == "write" and (held.folder.path / "started").exists()
        ]

    def _all(self) -> tuple[_Held, ...]:
        with self._lock:
            return tuple(self._held.values())

    def _work(self, held: _Held, settings: MachineSettings) -> None:
        try:
            self._work_to_the_end(held, settings)
        except AbandonedError:
            LOG.info("%s goes on without this worker", held.key)
        finally:
            held.stop.close()

    def _work_to_the_end(self, held: _Held, settings: MachineSettings) -> None:
        begun = held.folder.begun_at(self._tools.clock)
        outcome = self._perform(held, settings)
        finished_in = self._tools.clock() - begun
        self._store(held, outcome, outcome.to_result(held.folder.claimed, finished_in))
        with self._lock:
            del self._held[held.folder.token]
        try:
            self._leave_folder(held, outcome)
        except OSError as error:
            LOG.warning("the folder of %s stays on this disk: %s", held.key, error)
        self._on_end(Ended(str(held.spec.get("kind")), str(held.spec.get("account") or ""), outcome))

    def _leave_folder(self, held: _Held, outcome: Outcome) -> None:
        """Give back what the job used. Only now, because the files of the evidence may live in its folder."""
        is_writer = held.spec.get("access") == "write"
        if not outcome.session or (outcome.finished and not is_writer):
            # Nobody goes on there. A copy whose session may be resumed stays until its request is over.
            self._tools.copies.give_back(held.folder.path)
        self._tools.folders.close(held.folder)

    def _perform(self, held: _Held, settings: MachineSettings) -> Outcome:
        try:
            job = Job.from_dict(held.folder.claimed)
        except AdapterError as error:
            return failed(Cause.LAUNCH, str(error))

        def await_lease(stop: StopSignal) -> None:
            while not (held.confirmed.is_set() and self._lease_is_held()):
                if stop.wait(_LEASE_POLL_S):
                    raise StoppedError(f"stopped before it started: {stop.reason}")

        return perform(JobContext(job, held.folder, settings, self._tools, held.stop, await_lease))

    def _store(self, held: _Held, outcome: Outcome, result: dict[str, Any]) -> None:
        """Keep the result, and wait for space rather than lose it."""
        while True:
            try:
                return self._spool.put(result, outcome.files)
            except OSError as error:
                LOG.error("the result of %s cannot be stored, trying again: %s", held.key, error)
                held.stop.wait(_STORE_RETRY_S)
