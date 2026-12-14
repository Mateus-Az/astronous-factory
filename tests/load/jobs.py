"""Simulated jobs: an entry in a timer, with a folder that is a value and the effects that the rest can observe."""

import hashlib
import heapq
import itertools
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from astronous.adapters import Cause
from astronous.worker.context import Tools
from astronous.worker.facts import WatchedAgent
from astronous.worker.folders import JobFolder
from astronous.worker.holding import Ended
from astronous.worker.model import Evidence, MachineSettings, Outcome, failed
from astronous.worker.spool import Spool
from tests.load.behavior import Habits, play
from tests.load.truth import Attempt, Remotes, Witness


class Timer:
    """One thread that ends every simulated job at its time."""

    def __init__(self) -> None:
        self._entries: list[tuple[float, int, Callable[[], None]]] = []
        self._numbers = itertools.count()
        self._changed = threading.Condition()
        threading.Thread(target=self._run, name="timer", daemon=True).start()

    def after(self, seconds: float, action: Callable[[], None]) -> None:
        with self._changed:
            heapq.heappush(self._entries, (time.monotonic() + seconds, next(self._numbers), action))
            self._changed.notify()

    def _run(self) -> None:
        while True:
            with self._changed:
                while not self._entries or self._entries[0][0] > time.monotonic():
                    self._changed.wait(self._entries[0][0] - time.monotonic() if self._entries else None)
                action = heapq.heappop(self._entries)[2]
            action()


class Folders:
    """Job folders that exist only in memory. A key that was received before is never started again."""

    def __init__(self, root: Path) -> None:
        self._root = root
        self._done: dict[str, int] = {}

    def create(self, claimed: Mapping[str, Any]) -> JobFolder:
        return JobFolder(self._root, claimed)

    def open(self) -> tuple[JobFolder, ...]:
        return ()

    def close(self, folder: JobFolder) -> None:
        if folder.holds_session:
            self._done[folder.subject] = self._done.get(folder.subject, 0) + 1

    def leftovers(self) -> dict[str, int]:
        return dict(self._done)

    def remove_of(self, subject: str) -> int:
        return self._done.pop(subject, 0)


class Jobs:
    """Stands in for `HeldJobs`: the same calls, and an end that the timer brings."""

    def __init__(
        self, tools: Tools, spool: Spool, on_end: Callable[[Ended], None], world: "World", root: Path
    ) -> None:
        self._folders, self._remotes = tools.folders, tools.repositories
        self._spool, self._on_end, self._world, self._root = spool, on_end, world, root
        self._held: dict[str, JobFolder] = {}
        self._empty_since: deque[float] = deque()
        self._lock = threading.Lock()
        self.is_off = False

    def start(self, folder: JobFolder, _settings: MachineSettings) -> None:
        claimed, spec = folder.claimed, folder.claimed["spec"]
        is_agent = spec["kind"] == "agent"
        with self._lock:
            if self.is_off:
                return
            self._held[folder.token] = folder
            empty_since = self._empty_since.popleft() if is_agent and self._empty_since else None
        self._world.witness.begin(Attempt(str(claimed["key"]).rsplit("/", 3)[0], folder.token, is_agent))
        if empty_since is not None:
            self._world.witness.refilled(time.monotonic() - empty_since)
        planned = play(self._world.habits, claimed)
        self._world.timer.after(planned.seconds, lambda: self._finish(folder.token, planned.outcome))

    def _finish(self, token: str, outcome: Outcome) -> None:
        with self._lock:
            folder = self._held.get(token)
        if folder is None:
            return
        spec = folder.claimed["spec"]
        outcome = self._world.interfere(spec, outcome)
        outcome, files = self._complete(spec, outcome)
        self._spool.put(outcome.to_result(folder.claimed, 1.0), files)
        with self._lock:
            if self._held.pop(token, None) is None:
                return
            if spec["kind"] == "agent":
                self._empty_since.append(time.monotonic())
        self._world.witness.end(token, has_died=outcome.cause is Cause.CRASH)
        self._folders.close(folder)
        self._on_end(Ended(str(spec["kind"]), str(spec.get("account") or ""), outcome))

    def _complete(self, spec: Mapping[str, Any], outcome: Outcome) -> tuple[Outcome, dict[str, Path]]:
        """Do what has an effect outside the machine, or leaves a file."""
        if spec["kind"] == "clean_up":
            self._folders.remove_of(spec["subject"])
        if spec["kind"] == "merge" and not self._world.remotes.merge(spec["workspace"], spec["members"]):
            return failed(Cause.EXIT, "the base moved"), {}
        if not spec.get("files") or outcome.cause is not Cause.OK:
            return outcome, {}
        content = f"{spec['subject']} {spec['workspace']['start_commit']}".encode()
        sha256, path = hashlib.sha256(content).hexdigest(), self._root / "picture"
        path.write_bytes(content)
        found = tuple(Evidence(f"{name}.txt", name, sha256, len(content)) for name in spec["variants"])
        return replace(outcome, evidence=found), {sha256: path}

    def confirm(self, _keys: frozenset[str]) -> None:
        """A simulated job starts at once, because a claim is already the confirmation."""

    def stop(self, token: str, reason: str) -> None:
        self._finish(token, failed(Cause.STOPPED, reason))

    def stop_except(self, keys: frozenset[str], reason: str) -> None:
        for item in self.holding():
            if item["key"] not in keys:
                self.stop(item["token"], reason)

    def abandon(self, _wait_s: float) -> None:
        self.power_off()

    def power_off(self) -> None:
        """Everything on the machine ends at this moment and nobody is told."""
        with self._lock:
            self.is_off, held, self._held = True, self._held, {}
        for token in held:
            self._world.witness.end(token)

    def wait(self, _seconds: float) -> None:
        """Nothing runs that would have to end first."""

    def has(self, token: str) -> bool:
        with self._lock:
            return token in self._held

    def holding(self) -> list[dict[str, str]]:
        with self._lock:
            return [{"key": str(item.claimed["key"]), "token": token} for token, item in self._held.items()]

    def uses(self) -> list[Mapping[str, float]]:
        with self._lock:
            return [item.claimed["spec"]["uses"] for item in self._held.values()]

    def folder_of(self, _key: str) -> JobFolder | None:
        return None

    def watched_agents(self) -> list[WatchedAgent]:
        return []


class World:
    """What all simulated machines share."""

    def __init__(self, habits: Habits, remotes: Remotes) -> None:
        self.habits, self.remotes = habits, remotes
        self.timer, self.witness = Timer(), Witness()
        self.exhausted: set[str] = set()
        """Accounts without quota: the next answer of their agents is the refusal of the provider."""

    def interfere(self, spec: Mapping[str, Any], outcome: Outcome) -> Outcome:
        if spec.get("account") in self.exhausted:
            return failed(Cause.QUOTA, "usage limit reached", not_before_s=7200.0)
        return outcome
