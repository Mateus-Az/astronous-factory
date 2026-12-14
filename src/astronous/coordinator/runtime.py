"""The parts of a running coordinator in one place: what the routes and the threads share. Starts no thread."""

import hashlib
import secrets
import threading
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from astronous.config.model import Configuration
from astronous.coordinator.activation import read_active_flows
from astronous.coordinator.active import Active, activate
from astronous.coordinator.blobs import BlobStore
from astronous.coordinator.database import Database
from astronous.coordinator.leases import Terms, extend_leases
from astronous.coordinator.memory import Memory
from astronous.coordinator.orders import release_held
from astronous.coordinator.rows import dump
from astronous.coordinator.store import Change, Store


@dataclass
class Settling:
    """After an unclean end, nothing is granted until every machine that may still run something has joined.

    A power cut can lose the last commits, so an agent may be running that the tables do not know about.
    """

    missing: set[str] = field(default_factory=set)
    until: float = 0.0

    def is_over(self, now: float) -> bool:
        return not self.missing or now >= self.until


class Bells:
    """One per machine, rung when it may have something to claim. Ringing never waits."""

    def __init__(self) -> None:
        self._events: dict[str, threading.Event] = {}
        self.freed: Counter[str] = Counter()
        """How often each machine told that it has more room than it said before."""

    def of(self, machine: str) -> threading.Event:
        return self._events.setdefault(machine, threading.Event())

    def ring(self, machines: Iterable[str]) -> None:
        for machine in machines:
            self.of(machine).set()

    def ring_all(self) -> None:
        self.ring(list(self._events))


class Runtime:
    def __init__(
        self,
        configuration: Configuration,
        home: Path,
        clock: Callable[[], float],
        make_token: Callable[[], str] = lambda: secrets.token_hex(16),
    ) -> None:
        """Open the state and prepare to serve.

        Raises:
            StateError: The database is damaged or belongs to another version.
            ConfigError: A module refuses its settings.
        """
        self.home = home
        self.make_token = make_token
        self.boot = make_token()
        self.store = Store(Database(home / "state.db", self.boot), clock)
        self.blobs = BlobStore(home / "evidence")
        # LIMIT: attachments are never removed; remove them with their request when the disk they take matters.
        self.attachments = BlobStore(home / "attachments")
        self.memory = Memory()
        self.bells = Bells()
        self.stopping = threading.Event()
        self.swap = threading.Lock()
        """Held while the configuration is replaced."""
        self.store.listen(self._learn)
        try:
            self.active = self._prepare(configuration)
        except BaseException:
            self.store.close()
            raise

    @property
    def terms(self) -> Terms:
        factory = self.active.configuration.factory
        return Terms(factory.lease, factory.heartbeat, self.boot)

    def is_granting(self) -> bool:
        return not self.stopping.is_set() and self.settling.is_over(self.store.clock())

    def settle(self, machine: str) -> None:
        """Note that a machine joined, so what it runs is known."""
        self.settling.missing.discard(machine)
        if self.settling.is_over(self.store.clock()):
            self.memory.wake()
            self.bells.ring_all()

    def use(self, active: Active) -> None:
        """Replace the configuration and look at every open subject again, since limits or rules may differ."""
        self.active = active
        with self.store.database.read() as connection:
            keys = [
                row["id"] for row in connection.execute("SELECT id FROM subjects WHERE ended = 0 ORDER BY id")
            ]
        self.store.change(lambda change: change.due.update([*keys, *active.watched()]))

    def machine_settings(self, machine: str) -> dict[str, Any]:
        """Return all that the worker of a machine has to know, without any secret."""
        configuration = self.active.configuration
        found = configuration.machines[machine]
        accounts = [
            account
            for account in configuration.accounts.values()
            if account.enabled and machine in account.machines
        ]
        providers = {account.provider for account in accounts}
        adapters = {configuration.providers[name].adapter for name in providers}
        return {
            "machine": {
                "capacity": dict(found.capacity),
                "keep_free": dict(found.keep_free),
                "wrap": list(found.wrap),
                "sandbox": found.sandbox,
                "hold": {name: list(command) for name, command in found.hold.items()},
                "workspaces": dict(found.workspaces),
            },
            "adapters": {
                name: dict(configuration.adapters[name].settings)
                for name in sorted(adapters)
                if name in configuration.adapters
            },
            "accounts": {
                account.name: {
                    "home": account.home,
                    "adapter": configuration.providers[account.provider].adapter,
                }
                for account in accounts
            },
            "context_pack": dict(configuration.rules.get("context_pack", {})),
            "projects": {
                project.name: {
                    "repository": project.repository,
                    "base": project.base,
                    "workspace": dict(project.workspace),
                }
                for project in configuration.projects.values()
                if project.enabled and project.workspace is not None
            },
        }

    def settings_hash(self, machine: str) -> str:
        return hashlib.sha256(dump(self.machine_settings(machine)).encode()).hexdigest()[:16]

    def stop(self) -> None:
        """Let every waiting call return."""
        self.stopping.set()
        self.memory.wake()
        self.bells.ring_all()

    def _prepare(self, configuration: Configuration) -> Active:
        factory = configuration.factory

        def prepare(change: Change) -> tuple[Active, list[str]]:
            active = activate(configuration, read_active_flows(change, configuration), self.home)
            # What these jobs waited for is on the disk: opening the database made sure of it.
            release_held(change)
            return active, extend_leases(change, Terms(factory.lease, factory.heartbeat, self.boot))

        active, live = self.store.change(prepare)
        missing = set() if self.store.database.was_clean else set(live)
        self.settling = Settling(missing, self.store.clock() + factory.lease)
        with self.store.database.read() as connection:
            self.memory.rebuild(connection)
        self.memory.add(active.watched())
        return active

    def _learn(self, change: Change) -> None:
        self.memory.learn(change)
        self.bells.ring(change.machines)
