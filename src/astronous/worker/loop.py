"""The conversation of one machine with the coordinator: join, claim by free capacity, and one grouped heartbeat.

It never decides what happens next. Without a lease it stops its work, which may soon start on another machine.
"""

import logging
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from astronous.adapters import Cause
from astronous.adapters.identity import boot_id
from astronous.common.clock import Clock
from astronous.common.errors import AdapterError, AstronousError
from astronous.common.files import read_json, write_json
from astronous.knowledge.messaging import MessageError
from astronous.worker.client import Connection, RefusedError, UnreachableError
from astronous.worker.hold import Holds
from astronous.worker.holding import Ended, HeldJobs
from astronous.worker.lease import Lease, load_lease, save_lease
from astronous.worker.model import MachineSettings, failed
from astronous.worker.parts import Parts, installed_version
from astronous.worker.pauses import Pauses
from astronous.worker.prompt import MESSAGES
from astronous.worker.quota import QuotaQuestions, to_notes
from astronous.worker.sensors import free_capacity, is_below_reserve

LOG = logging.getLogger(__name__)
RETRY_S = 2.0
_DEFAULT_HEARTBEAT_S = 10.0
_FATAL = {
    "session_replaced": "another worker runs with the name of this machine; stop one of them",
    "unknown_machine": "this machine is not in the configuration; add it and reload",
}


class MachineLostError(AstronousError):
    """This worker may no longer act for its machine."""


class Machine:
    """One machine's session. `beat` and `claim` run in different threads, each with its own connection."""

    def __init__(self, root: Path, parts: Parts) -> None:
        self._root = root
        self._parts = parts
        self._clock: Clock = parts.tools.clock
        self._lease = load_lease(root / "lease.json")
        self._session = ""
        self._settings_hash = ""
        self._pauses = Pauses()
        self._settings = MachineSettings.from_dict(read_json(root / "settings.json", {}))
        self._use_copies()
        self.spool = parts.spool
        self.heartbeat_s = _DEFAULT_HEARTBEAT_S
        self.watch: list[Mapping[str, Any]] = []
        self.watch_changed = threading.Event()
        self.wake = threading.Event()
        """Set when there is something to say before the next heartbeat."""
        self.room = threading.Event()
        """Set when this machine may be able to take work that it could not take before."""
        self.holds = Holds()
        self.holds.use(self._settings.hold)
        self._quota = QuotaQuestions(parts.tools.quota, self._clock)
        self.jobs = HeldJobs(parts.tools, parts.spool, self._holds_lease, self._job_ended)

    @property
    def is_joined(self) -> bool:
        return bool(self._session)

    def go_on(self) -> None:
        """Take back the jobs of a worker that ended. Their processes were never interrupted."""
        for folder in self._parts.tools.folders.open():
            if self.spool.has(folder.token):
                try:
                    self._parts.tools.folders.close(folder)
                except OSError as error:
                    LOG.warning("%s stays on this disk: %s", folder.path, error)
            else:
                self.jobs.start(folder, self._settings)

    def beat(self, connection: Connection) -> None:
        """Join or renew. Without an answer until the lease ends, stop all work.

        Raises:
            UnreachableError: No answer this time.
            MachineLostError: The coordinator does not accept this worker any more. Its work was stopped.
        """
        if self._lease.is_lost(self._clock()):
            self._session, self._lease = "", Lease()
            self.jobs.stop_except(frozenset(), "the lease of this machine ended without an answer")
        try:
            if self.is_joined:
                self._sync(connection)
            else:
                self._join(connection)
        except RefusedError as error:
            self._refused(error)
        except (KeyError, TypeError, ValueError) as error:
            raise UnreachableError(f"the coordinator sent an incomplete answer: {error!r}") from error

    def claim(self, connection: Connection, free: Mapping[str, float]) -> int:
        """Ask for work that fits in `free` and start it. Returns how many jobs came.

        Raises:
            UnreachableError: No answer. A job granted in a lost answer is closed by the coordinator.
        """
        session = self._session
        # With work in hand, places open while the request waits; a short wait offers them soon.
        wait_s = 5.0 if self.jobs.holding() else 20.0
        try:
            claimed = connection.claim({"worker_session": session, "free": free}, wait_s)
        except RefusedError as error:
            LOG.warning("%s", error)
            # Anything else is for the next heartbeat to find out: joining again here would take the machine back from
            # the worker that replaced this one. The other thread may also have joined while this answer travelled.
            if error.code == "join_again" and self._session == session:
                self._session = ""
            self.wake.set()
            return 0
        for item in claimed:
            self._receive(item)
        return len(claimed)

    def free(self) -> dict[str, float]:
        """Return what this machine offers now; nothing without a session or below what must stay free."""
        if not self.is_joined:
            return {}
        settings, measured = self._settings, self._parts.sensors.measure()
        if is_below_reserve(measured, settings.keep_free):
            return {}
        return self.holds.limit(
            free_capacity(settings.capacity, self.jobs.uses(), measured, settings.keep_free)
        )

    def ask_owner(self) -> None:
        """Find out what the owner of this machine keeps, and say at once what changed."""
        if self.holds.look():
            self.wake.set()
            self.room.set()

    def ask_quota(self) -> None:
        """Find out how much of each account is used, where an adapter declares a program for it."""
        if self._quota.ask(self._settings):
            self.wake.set()

    def seconds_to_next_beat(self) -> float:
        return self.heartbeat_s if self.is_joined else RETRY_S

    def _holds_lease(self) -> bool:
        return self._lease.is_held(self._clock())

    def _join(self, connection: Connection) -> None:
        sent_at = self._clock()
        body = {
            "boot_id": boot_id(),
            "worker_version": installed_version(),
            "measured": self._parts.sensors.measure(),
            "holds": dict(self.holds.answers),
            # Accepted results too: after a power cut the coordinator may know neither the result nor the job.
            "holding": self.jobs.holding() + self.spool.known(),
        }
        answer = connection.join(body)
        # A repeated join means the settings changed or the coordinator did: say everything again.
        self.spool.meet(str(answer["coordinator_boot"]))
        self._parts.board.forget_sent()
        self._use(answer.get("settings") or {}, str(answer.get("settings_hash") or ""))
        self.heartbeat_s = float(answer.get("heartbeat_s") or _DEFAULT_HEARTBEAT_S)
        self._renew(sent_at, answer)
        kept = frozenset(str(key) for key in answer.get("keep") or ())
        self.jobs.stop_except(kept, "the coordinator gave this job to somebody else, or ended it")
        self.spool.drop(str(key) for key in answer.get("stop") or ())
        self.jobs.confirm(kept)
        self._session = str(answer["worker_session"])
        self.wake.set()
        self.room.set()

    def _sync(self, connection: Connection) -> None:
        parts, sent_at = self._parts, self._clock()
        facts, receipts, pauses = parts.board.waiting(), parts.mailbox.receipts(), self._pauses.waiting()
        results, quota = parts.spool.ready(), parts.tools.quota.waiting()
        tokens = [item["token"] for item in self.jobs.holding() + parts.spool.unanswered()]
        answer = connection.sync(
            {
                "worker_session": self._session,
                "measured": parts.sensors.measure(),
                "holds": dict(self.holds.answers),
                "holding": sorted(set(tokens)),
                "results": results,
                "facts": [fact.to_dict(sent_at - seen_at) for fact, seen_at in facts],
                "accounts": [*(pause.to_dict(sent_at) for pause in pauses), *to_notes(quota, sent_at)],
                "receipts": receipts,
            }
        )
        self._renew(sent_at, answer)
        parts.board.sent(fact for fact, _ in facts)
        parts.mailbox.reported(receipts)
        self._pauses.sent(pauses)
        parts.tools.quota.sent(quota)
        self._take_orders(answer)
        if answer.get("accepted") and parts.spool.ready():
            self.wake.set()

    def _take_orders(self, answer: Mapping[str, Any]) -> None:
        spool = self.spool
        spool.accept(str(key) for key in answer.get("accepted") or ())
        spool.drop(str(item["key"]) for item in answer.get("refused") or ())
        spool.purge()
        for item in answer.get("stop") or ():
            token = str(item["token"])
            self.jobs.stop(token, str(item.get("reason") or "the coordinator stopped it"))
            spool.drop_token(token)
        for message in answer.get("messages") or ():
            self._deliver(message)
        watch = list(answer.get("watch") or ())
        if watch != self.watch:
            self.watch = watch
            self.watch_changed.set()
        if (answer.get("settings_hash") or self._settings_hash) != self._settings_hash:
            # Only `join` brings settings. The agents go on: they are in `keep`.
            self._session = ""
            self.wake.set()

    def _deliver(self, message: Mapping[str, Any]) -> None:
        folder = self.jobs.folder_of(str(message["key"]))
        if folder is None:
            return
        try:
            self._parts.mailbox.deliver(message, folder.path / MESSAGES)
        except MessageError as error:
            LOG.warning("message %s was not delivered: %s", message["id"], error)

    def _receive(self, claimed: Mapping[str, Any]) -> None:
        try:
            folder = self._parts.tools.folders.create(claimed)
        except AdapterError as error:
            token = str(claimed["token"])
            if not self.spool.has(token) and not self.jobs.has(token):
                self.spool.put(failed(Cause.LAUNCH, str(error)).to_result(claimed, 0.0), {})
                self.wake.set()
            return
        self.jobs.start(folder, self._settings)
        self.jobs.confirm(frozenset({str(claimed["key"])}))

    def _refused(self, error: RefusedError) -> None:
        LOG.warning("%s", error)
        if error.code in _FATAL:
            self.jobs.stop_except(frozenset(), _FATAL[error.code])
            raise MachineLostError(_FATAL[error.code]) from error
        if error.code == "join_again":
            self._session = ""
            self.wake.set()
            return
        raise UnreachableError(str(error)) from error

    def _use(self, settings: Mapping[str, Any], settings_hash: str) -> None:
        self._settings = MachineSettings.from_dict(settings)
        self._use_copies()
        self._settings_hash = settings_hash
        self.holds.use(self._settings.hold)
        # A restarted worker needs them to understand agents that run before it can join.
        write_json(self._root / "settings.json", settings)

    def _use_copies(self) -> None:
        self._parts.tools.copies.use(self._settings.workspaces, self._settings.projects)

    def _renew(self, sent_at: float, answer: Mapping[str, Any]) -> None:
        self._lease = self._lease.renewed(sent_at, float(answer["lease_s"]))
        save_lease(self._root / "lease.json", self._lease)

    def _job_ended(self, ended: Ended) -> None:
        outcome = ended.outcome
        if ended.account and outcome.cause in (Cause.QUOTA, Cause.LOGIN):
            self._pauses.add(ended.account, outcome, self._clock())
        if ended.kind == "merge":
            # The base just moved, and only a look at the remote proves it.
            self.watch_changed.set()
        self.wake.set()
        self.room.set()
