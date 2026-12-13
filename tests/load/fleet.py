"""Simulated machines: the worker's own session, claims, heartbeats, lease and spool, with a timer instead of a process.

Only three things are pretended: a job is an entry in a timer, its folder is a value, and Git is `truth.Remotes`.
"""

import threading
from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest import mock

from astronous.common.clock import system_clock
from astronous.safety.loop_guard import LoopGuard, StateStore
from astronous.safety.loop_guard import load_config as load_loop_guard
from astronous.worker import service
from astronous.worker.client import Address, Connection, UnreachableError
from astronous.worker.context import Tools
from astronous.worker.facts import RepositoryWatch
from astronous.worker.holding import Ended
from astronous.worker.loop import Machine
from astronous.worker.observer import Observer
from astronous.worker.parts import Parts
from astronous.worker.spool import Spool
from tests.load.jobs import Folders, Jobs, World

OBSERVE_S = 30.0


class Cable(Connection):
    """The connection of a machine, with a plug: pulled out, a request is lost, and so is an answer under way."""

    def __init__(self, address: Address, secret: str, machine: str, is_cut: threading.Event) -> None:
        super().__init__(address, secret, machine)
        self._is_cut = is_cut

    def _request(
        self, method: str, route: str, body: Any, headers: Mapping[str, str], timeout_s: float
    ) -> dict[str, Any]:
        self._require_plug()
        answer = super()._request(method, route, body, headers, timeout_s)
        self._require_plug()
        return answer

    def _require_plug(self) -> None:
        if self._is_cut.is_set():
            raise UnreachableError("the network of this machine is down")


class SimulatedMachine:
    def __init__(self, name: str, root: Path, world: World, address: Address, secret: str) -> None:
        self.name = name
        self._root, self._world = root / name, world
        self._address, self._secret = address, secret
        self._stop, self._is_cut = threading.Event(), threading.Event()
        self._root.mkdir(parents=True)
        self._machine, self._parts = self._build()

    def start(self) -> None:
        machine, stop = self._machine, self._stop
        loops = (service._beat_until, service._claim_until, service._upload_until)
        for loop in loops:
            link = Cable(self._address, self._secret, self.name, self._is_cut)
            body = lambda loop=loop, link=link: loop(machine, link, stop)  # noqa: E731
            threading.Thread(target=body, name=f"{self.name}-{loop.__name__}", daemon=True).start()
        guard = LoopGuard(StateStore(self._root / "loop_guard", system_clock), load_loop_guard())
        watch = RepositoryWatch(self._parts.tools.repositories)
        observer = Observer(machine, self._parts, watch, guard, OBSERVE_S)
        threading.Thread(target=observer.run, args=(stop,), name=f"{self.name}-observe", daemon=True).start()

    def power_off(self) -> None:
        self._is_cut.set()
        self._machine.jobs.power_off()  # type: ignore[attr-defined]
        self._stop.set()

    def stop(self) -> None:
        self._stop.set()

    def cut(self) -> None:
        self._is_cut.set()

    def plug_in(self) -> None:
        self._is_cut.clear()

    def _build(self) -> tuple[Machine, Parts]:
        world, root = self._world, self._root
        _, real = service.build(root)
        tools = replace(real.tools, repositories=world.remotes, folders=Folders(root))  # type: ignore[arg-type]
        parts = replace(real, tools=tools, sensors=_Endless())  # type: ignore[arg-type]

        def make_jobs(tools: Tools, spool: Spool, _lease: object, on_end: Callable[[Ended], None]) -> Jobs:
            return Jobs(tools, spool, on_end, world, root)

        with mock.patch("astronous.worker.loop.HeldJobs", make_jobs):
            return Machine(root, parts), parts


class _Endless:
    """Sensors that report nothing, so that the declared capacity counts and not the load of this computer."""

    def measure(self) -> dict[str, float]:
        return {}
