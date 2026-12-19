"""Entry point of the worker: builds its parts, keeps one thread per conversation and closes without stopping agents."""

import logging
import os
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from astronous.common.access import remedy_if_exposed
from astronous.common.clock import Clock, system_clock
from astronous.common.errors import AstronousError, ConfigError
from astronous.common.files import decode_written
from astronous.common.locks import try_lock
from astronous.common.names import problem_of
from astronous.knowledge.rulebook import OwnerRules
from astronous.observability.output_digest import load_settings as load_digest_settings
from astronous.quality.findings import Settler
from astronous.quality.findings import load_settings as load_findings_settings
from astronous.quality.roles import load_config as load_roles
from astronous.safety.loop_guard import LoopGuard, StateStore
from astronous.safety.loop_guard import load_config as load_loop_guard
from astronous.safety.secrets_gate import Gate
from astronous.safety.secrets_gate import load_settings as load_secret_rules
from astronous.worker.client import Address, Connection, RefusedError, UnreachableError
from astronous.worker.context import Tools, no_attachments, no_evidence
from astronous.worker.copies import Copies
from astronous.worker.facts import FactBoard, RepositoryWatch
from astronous.worker.folders import JobFolders, SessionTrees
from astronous.worker.lease import boot_clock
from astronous.worker.loop import RETRY_S, Machine, MachineLostError
from astronous.worker.mailbox import Mailbox
from astronous.worker.observer import Observer
from astronous.worker.parts import Parts
from astronous.worker.quota import QuotaBoard
from astronous.worker.sensors import Sensors
from astronous.worker.spool import Spool
from astronous.worker.workspace import Repositories

LOG = logging.getLogger(__name__)
_GROUPING_S = 0.01
"""Results that end together travel together."""
_OBSERVE_S = 30.0
_COPIES_S = 60.0
_ASK_OWNER_S = 15.0
"""Pause between two questions to the owner of the machine."""
_ASK_QUOTA_S = 5.0
"""Pause between two looks at whose turn it is; each adapter declares how often its program runs."""
_STOP_CHECK_S = 0.5
"""Longest time until a worker that waits for its next heartbeat notices that it has to end."""
_CLOSE_S = 5.0


@dataclass(frozen=True)
class WorkerSettings:
    machine: str
    url: str
    secret_file: Path
    home: Path


def run(settings: WorkerSettings, stop: threading.Event) -> None:
    """Work for the coordinator until `stop` is set. Agents that run then go on, and the next worker finds them.

    Raises:
        ConfigError: The address, the secret or the name of the machine is not usable.
        MachineLostError: The coordinator gave this machine to another worker, or does not know it.
        AstronousError: Another worker of this machine is running here.
    """
    root = settings.home / "worker" / folder_name(settings.machine)
    address, secret = Address.parse(settings.url), _read_secret(settings.secret_file)
    with _only_worker(root / "worker.lock"):

        def connect() -> Connection:
            return Connection(address, secret, settings.machine)

        def fetch_attachment(sha256: str) -> bytes:
            with closing(connect()) as link:
                return link.get_attachment(sha256)

        def fetch_evidence(sha256: str) -> bytes:
            with closing(connect()) as link:
                return link.get_evidence(sha256)

        machine, parts = build(root, fetch_attachment=fetch_attachment, fetch_evidence=fetch_evidence)
        machine.go_on()
        observer = Observer(
            machine, parts, RepositoryWatch(parts.tools.repositories), _loop_guard(root), _OBSERVE_S
        )

        threads = [
            _thread("claim", lambda: _with(connect(), lambda link: _claim_until(machine, link, stop))),
            _thread("evidence", lambda: _with(connect(), lambda link: _upload_until(machine, link, stop))),
            _thread("observe", lambda: observer.run(stop)),
            _thread("hold", lambda: _ask_owner_until(machine, stop)),
            _thread("quota", lambda: _ask_quota_until(machine, stop)),
            _thread("copies", lambda: _look_after_copies(parts.tools.copies, stop)),
        ]
        try:
            _with(connect(), lambda link: _beat_until(machine, link, stop))
        finally:
            stop.set()
            machine.watch_changed.set()
            machine.holds.changed.set()
            machine.room.set()
            machine.jobs.abandon(_CLOSE_S)
            for thread in threads:
                thread.join(_CLOSE_S)


def _look_after_copies(copies: Copies, stop: threading.Event) -> None:
    while not stop.is_set():
        try:
            copies.look_after()
        except (AstronousError, OSError) as error:
            LOG.warning("the pool of copies: %s", error)
        stop.wait(_COPIES_S)


def build(
    root: Path,
    clock: Clock = boot_clock,
    fetch_attachment: Callable[[str], bytes] = no_attachments,
    fetch_evidence: Callable[[str], bytes] = no_evidence,
) -> tuple[Machine, Parts]:
    """Wire the real parts of one machine whose files live in `root`."""
    root.mkdir(parents=True, exist_ok=True)
    home, roles = root.parents[1], load_roles()
    environ = {**os.environ, "ASTRONOUS_HOME": str(home)}
    repositories = Repositories(root / "repositories")
    copies = Copies(home / "workspaces", root / "work", repositories)
    tools = Tools(
        home=home,
        repositories=repositories,
        folders=JobFolders(root / "work", copies.give_back),
        copies=copies,
        sessions=SessionTrees(root / "sessions"),
        roles=roles,
        gate=Gate(load_secret_rules(home / "config" / "secrets_gate.yaml"), (), date.today()),
        digest=load_digest_settings(environ),
        owner=OwnerRules(home),
        settler=Settler(load_findings_settings(None, environ), roles, environ),
        quota=QuotaBoard(),
        clock=clock,
        wall_clock=system_clock,
        fetch_attachment=fetch_attachment,
        fetch_evidence=fetch_evidence,
    )
    parts = Parts(tools, Spool(root / "spool", clock), Sensors(root), FactBoard(), Mailbox(system_clock))
    return Machine(root, parts), parts


def _with(connection: Connection, body: Callable[[Connection], None]) -> None:
    with closing(connection):
        body(connection)


def _beat_until(machine: Machine, connection: Connection, stop: threading.Event) -> None:
    while not stop.is_set():
        pause = RETRY_S
        machine.wake.clear()
        try:
            machine.beat(connection)
            pause = machine.seconds_to_next_beat()
        except MachineLostError:
            # Its agents must be gone before this process is.
            machine.jobs.wait(30.0)
            raise
        except (AstronousError, OSError) as error:
            # A full disk too: what could not be written is asked and answered again at the next heartbeat.
            LOG.warning("%s", error)
            stop.wait(RETRY_S)
            continue
        next_beat = time.monotonic() + pause
        while not machine.wake.wait(min(_STOP_CHECK_S, pause)) and time.monotonic() < next_beat:
            if stop.is_set():
                return
        time.sleep(_GROUPING_S)


def _claim_until(machine: Machine, connection: Connection, stop: threading.Event) -> None:
    while not stop.is_set():
        machine.room.clear()
        try:
            free = machine.free()
            if not any(free.values()):
                machine.room.wait(RETRY_S)
            elif not machine.claim(connection, free):
                stop.wait(_GROUPING_S)
        except (AstronousError, OSError) as error:
            LOG.warning("no work claimed: %s", error)
            stop.wait(RETRY_S)


def _ask_owner_until(machine: Machine, stop: threading.Event) -> None:
    while not stop.is_set():
        machine.holds.changed.clear()
        machine.ask_owner()
        if not stop.is_set():
            machine.holds.changed.wait(_ASK_OWNER_S)


def _ask_quota_until(machine: Machine, stop: threading.Event) -> None:
    while not stop.is_set():
        try:
            machine.ask_quota()
        except OSError as error:
            LOG.warning("no quota was read: %s", error)
        stop.wait(_ASK_QUOTA_S)


def _upload_until(machine: Machine, connection: Connection, stop: threading.Event) -> None:
    spool = machine.spool
    while not stop.wait(0.05):
        for sha256 in spool.missing_evidence():
            try:
                spool.upload(connection, sha256)
                machine.wake.set()
            except (UnreachableError, RefusedError, OSError) as error:
                LOG.warning("evidence %s was not stored: %s", sha256[:12], error)
                stop.wait(RETRY_S)


def _thread(name: str, body: Callable[[], None]) -> threading.Thread:
    thread = threading.Thread(target=body, name=name, daemon=True)
    thread.start()
    return thread


def _loop_guard(root: Path) -> LoopGuard:
    own = root.parents[1] / "config" / "loop_guard.yaml"
    return LoopGuard(StateStore(root / "loop_guard", system_clock), load_loop_guard(own))


def folder_name(machine: str) -> str:
    if not machine or machine.startswith(".") or "/" in machine or problem_of(machine):
        raise ConfigError(f"{machine!r} cannot be the name of a machine")
    return machine


def _read_secret(path: Path) -> str:
    try:
        remedy, secret = remedy_if_exposed(path), decode_written(path.read_bytes()).strip()
    except (OSError, UnicodeDecodeError) as error:
        raise ConfigError(f"the worker secret cannot be read: {error}") from error
    if remedy:
        raise ConfigError(f"{path} can be read by other users; run: {remedy}")
    if not secret or not secret.isascii():
        raise ConfigError(f"{path} must hold one line of ASCII text")
    return secret


@contextmanager
def _only_worker(path: Path) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as stream:
        try:
            try_lock(stream)
        except BlockingIOError as error:
            raise AstronousError("a worker for this machine already runs here; stop it first") from error
        yield
