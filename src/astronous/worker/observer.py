"""The slow round of the worker: repositories, agents that may be stuck, and folders left behind, as facts."""

import logging
import threading

from astronous.common.errors import AstronousError
from astronous.safety.loop_guard import LoopGuard
from astronous.worker.facts import Fact, RepositoryWatch, agent_advice
from astronous.worker.loop import Machine
from astronous.worker.parts import Parts

LOG = logging.getLogger(__name__)
_ADVICE_EVERY_S = 240.0
"""The engine trusts an advice for 10 minutes; each one costs a look at the whole tree of the agent."""


class Observer:
    """Runs in its own thread, so a slow remote never delays a heartbeat."""

    def __init__(
        self, machine: Machine, parts: Parts, watch: RepositoryWatch, guard: LoopGuard, every_s: float
    ) -> None:
        self._machine = machine
        self._parts = parts
        self._watch = watch
        self._guard = guard
        self._every_s = every_s
        self._advised: dict[str, float] = {}
        self._subjects: frozenset[str] = frozenset()

    def run(self, stop: threading.Event) -> None:
        """Look at every round, and at once when the coordinator asks about something else."""
        while not stop.is_set():
            self._machine.watch_changed.wait(self._every_s)
            self._machine.watch_changed.clear()
            if self._machine.is_joined and not stop.is_set():
                self.look()

    def look(self) -> None:
        """Observe everything once and post what is known."""
        now = self._parts.tools.clock()
        facts = [*self._repository_facts(), *self._advice(now), *self._leftovers()]
        for fact in facts:
            self._parts.board.post(fact, now)
        self._parts.board.keep_only((fact.key, fact.basis) for fact in facts)
        if self._parts.board.waiting():
            self._machine.wake.set()

    def _repository_facts(self) -> list[Fact]:
        facts = []
        for item in list(self._machine.watch):
            try:
                facts += self._watch.observe(item)
            except (AstronousError, OSError, KeyError) as error:
                LOG.warning("repository of %s was not observed: %s", item.get("project"), error)
        return facts

    def _advice(self, now: float) -> list[Fact]:
        agents = self._machine.jobs.watched_agents()
        self._advised = {agent.key: self._advised.get(agent.key, -_ADVICE_EVERY_S) for agent in agents}
        due = [agent for agent in agents if now - self._advised[agent.key] >= _ADVICE_EVERY_S]
        self._advised.update({agent.key: now for agent in due})
        return agent_advice(self._guard, due)

    def _leftovers(self) -> list[Fact]:
        counts = self._parts.tools.folders.leftovers()
        gone = self._subjects - counts.keys()
        self._subjects = frozenset(counts)
        return [
            Fact(f"{subject}/leftovers.proven", count)
            for subject, count in [*sorted(counts.items()), *((subject, 0) for subject in sorted(gone))]
        ]
