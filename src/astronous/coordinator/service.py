"""Starts and stops the coordinator: the lock, the threads and the server. The command line calls `serve`."""

import logging
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from astronous.common.clock import Clock, system_clock
from astronous.common.errors import ConfigError, StateError
from astronous.common.locks import try_lock
from astronous.config.model import Configuration, Loaded
from astronous.coordinator.announcer import Announcer
from astronous.coordinator.api import Api, Role
from astronous.coordinator.cleaner import Cleaner
from astronous.coordinator.code_host import CodeHosts
from astronous.coordinator.cycle import Cycles
from astronous.coordinator.errors import StorageError
from astronous.coordinator.lesson_keeper import LessonKeeper
from astronous.coordinator.operator_routes import OperatorRoutes
from astronous.coordinator.retention import remove_old
from astronous.coordinator.runtime import Runtime
from astronous.coordinator.server import Door, Server, open_server
from astronous.coordinator.signal_reader import SignalReader
from astronous.coordinator.worker_routes import WorkerRoutes

_log = logging.getLogger(__name__)
GROUPING_S = 0.01
"""Pause before a cycle, so that results arriving together are decided together."""
STORAGE_PAUSE_S = 1.0
CLEANING_EVERY_S = 600.0
_STOP_CHECK_S = 0.5


def serve(loaded: Loaded, home: Path, stop: threading.Event, clock: Clock = system_clock) -> None:
    """Run the coordinator until `stop` is set.

    Raises:
        AstronousError: Another one runs in this home, the state is damaged, or the address is taken.
    """
    for warning in loaded.warnings:
        _log.warning("%s", warning)
    with Coordinator(loaded.configuration, home, clock):
        # On Windows a wait without a limit cannot be interrupted, so the handler of Ctrl+C would never run.
        while not stop.wait(_STOP_CHECK_S):
            pass


class Coordinator:
    """A running coordinator; a context manager, so that every thread ends whatever happens."""

    def __init__(self, configuration: Configuration, home: Path, clock: Clock = system_clock) -> None:
        self._configuration = configuration
        self._home = home
        self._clock = clock

    def __enter__(self) -> "Coordinator":
        self._lock = _hold_lock(self._home / "coordinator.lock")
        self._lock.__enter__()
        try:
            self.runtime = Runtime(self._configuration, self._home, self._clock)
            try:
                announcer = Announcer(self.runtime, self._home, self._clock)
                signals = SignalReader(self.runtime, self._home, self._clock)
                lessons = LessonKeeper(self.runtime, self._home, self._clock)
                cleaner = Cleaner(self.runtime, self._home)
                self._code_hosts = CodeHosts(self.runtime, self._home, self._clock)
                self._server = self._open_server()
            except BaseException:
                self.runtime.store.close()
                raise
        except BaseException:
            self._lock.__exit__(None, None, None)
            raise
        self._threads = [
            threading.Thread(target=self._server.serve_forever, args=(0.05,), name="server"),
            threading.Thread(target=self._decide, name="cycles"),
        ]
        for thread in self._threads:
            thread.start()
        # Daemons, because a slow program of a person must not hold back the end; what is cut short is repeated.
        self._companions = [
            threading.Thread(target=part.run, args=(self.runtime.stopping,), name=name, daemon=True)
            for name, part in (
                ("notices", announcer),
                ("signals", signals),
                ("lessons", lessons),
                ("cleanup", cleaner),
            )
            if part.is_wanted
        ]
        for thread in self._companions:
            thread.start()
        self._code_hosts.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.runtime.stop()
        self._server.shutdown()
        self._server.server_close()
        for thread in self._threads:
            thread.join()
        self._code_hosts.stop()
        for thread in self._companions:
            thread.join(1.0)
        self.runtime.store.close()
        self._lock.__exit__(None, None, None)

    @property
    def port(self) -> int:
        return int(self._server.server_address[1])

    def _open_server(self) -> Server:
        factory = self._configuration.factory
        api = Api([*WorkerRoutes(self.runtime).routes(), *OperatorRoutes(self.runtime).routes()])
        secrets = {
            Role.WORKER: _read_secret(factory.worker_secret),
            Role.OPERATOR: _read_secret(factory.operator_secret),
        }
        if secrets[Role.WORKER] == secrets[Role.OPERATOR]:
            raise ConfigError(
                "the worker and the operator have the same secret, so an agent could approve its own work"
            )
        hosts = frozenset(
            {factory.host.lower(), "localhost", "127.0.0.1", *(name.lower() for name in factory.hosts)}
        )
        door = Door(secrets, hosts, lambda: "ok" if self.runtime.is_granting() else "settling")
        try:
            return open_server(factory.host, factory.port, api, door)
        except OSError as error:
            raise ConfigError(f"cannot listen on {factory.host}:{factory.port}: {error}") from error

    def _decide(self) -> None:
        """Run cycles while there is something due, and clean up while there is not."""
        runtime = self.runtime
        cycles = Cycles(runtime.store, runtime.memory, lambda: runtime.active)
        next_look = next_cleaning = time.monotonic()
        while not runtime.stopping.is_set():
            if time.monotonic() >= next_look:
                # Measures, pauses and silent machines change without an event.
                runtime.memory.waiting.reopen()
                next_look = time.monotonic() + runtime.terms.heartbeat
            try:
                looked_at = cycles.run() if runtime.is_granting() else 0
                if not looked_at and time.monotonic() >= next_cleaning:
                    next_cleaning = time.monotonic() + (0.0 if self._clean() else CLEANING_EVERY_S)
            except StorageError as error:
                _log.error("%s", error)
                runtime.stopping.wait(STORAGE_PAUSE_S)
                continue
            except Exception:
                _log.exception("a cycle failed")
                runtime.stopping.wait(STORAGE_PAUSE_S)
                continue
            if not looked_at:
                runtime.memory.wait_for_news(min(1.0, runtime.terms.heartbeat))
                time.sleep(GROUPING_S)

    def _clean(self) -> int:
        removed, files = self.runtime.store.change(remove_old)
        self.runtime.blobs.remove(files)
        return removed


@contextmanager
def _hold_lock(path: Path) -> Iterator[None]:
    """Refuse a second coordinator at once; `common.files.exclusive_lock` would wait for the first to end."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as stream:
        try:
            try_lock(stream)
        except BlockingIOError as error:
            raise StateError(f"another coordinator already runs in {path.parent}; stop it first") from error
        yield


def _read_secret(path: Path) -> str:
    try:
        secret = path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError) as error:
        raise ConfigError(f"cannot read the secret {path}: {error}") from error
    if len(secret) < 16 or not secret.isascii() or not secret.isprintable():
        raise ConfigError(f"the secret in {path} needs at least 16 plain characters")
    return secret
