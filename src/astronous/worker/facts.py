"""Observes repositories and agents for the coordinator. Each fact is sent when it changes, not on every heartbeat."""

import threading
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from astronous.safety.loop_guard import Action, Event, LoopGuard
from astronous.worker.collisions import CollisionWatch
from astronous.worker.workspace import Repositories, Repository

_MOST_FILES = 1000
"""Files a moved base names; agents hear only of those where they work."""
_ADVICE = {Action.INTERRUPT: "stop", Action.ESCALATE: "escalate", Action.HALT: "escalate"}


@dataclass(frozen=True)
class Fact:
    key: str
    value: Any
    basis: str = ""
    reason: str = ""
    expires: bool = False
    """The coordinator only trusts it for some minutes, so it is sent again although it did not change."""

    def to_dict(self, age_s: float) -> dict[str, Any]:
        return {
            "key": self.key,
            "value": self.value,
            "status": "known",
            "basis": self.basis,
            "age_s": round(age_s, 3),
            "evidence": "",
            "reason": self.reason,
        }


class FactBoard:
    """Facts that wait to be sent. A newer observation replaces the one that waits."""

    def __init__(self) -> None:
        self._waiting: dict[tuple[str, str], tuple[Fact, float]] = {}
        self._sent: dict[tuple[str, str], Fact] = {}
        self._lock = threading.Lock()

    def post(self, fact: Fact, now: float) -> None:
        """Queue a fact, unless the coordinator already has exactly this one."""
        name = (fact.key, fact.basis)
        with self._lock:
            if self._sent.get(name) == fact and not fact.expires:
                self._waiting.pop(name, None)
            elif name not in self._waiting or self._waiting[name][0] != fact:
                self._waiting[name] = (fact, now)

    def waiting(self) -> tuple[tuple[Fact, float], ...]:
        with self._lock:
            return tuple(self._waiting.values())

    def sent(self, facts: Iterable[Fact]) -> None:
        with self._lock:
            for fact in facts:
                name = (fact.key, fact.basis)
                self._sent[name] = fact
                if name in self._waiting and self._waiting[name][0] == fact:
                    del self._waiting[name]

    def forget_sent(self) -> None:
        """Send everything again as it is observed: the coordinator may have lost what it had."""
        with self._lock:
            self._sent.clear()

    def keep_only(self, names: Iterable[tuple[str, str]]) -> None:
        """Drop what nobody watches any more, so that the memory follows the open work and not the history."""
        kept = frozenset(names)
        with self._lock:
            self._sent = {name: fact for name, fact in self._sent.items() if name in kept}


@dataclass
class _Seen:
    base: str = ""
    answered: dict[tuple[str, str], bool] = field(default_factory=dict)


class RepositoryWatch:
    """Answers, for each watched repository, where its base is, which commits it contains and which ones collide."""

    def __init__(self, repositories: Repositories) -> None:
        self._repositories = repositories
        self._collisions = CollisionWatch()
        self._seen: dict[str, _Seen] = {}

    def observe(self, item: Mapping[str, Any]) -> list[Fact]:
        """Ask the remote once; commits are compared again only when the base moved.

        Raises:
            GitError: The remote cannot be reached. Nothing is known then, so nothing is said.
        """
        project, repository = str(item["project"]), self._repositories.get(str(item["repository"]))
        base = repository.remote_tip(str(item["base"]).removeprefix("origin/"))
        seen = self._seen.setdefault(project, _Seen())
        if base != seen.base:
            seen.base, seen.answered = base, {}
        if not base:
            return []
        wanted = {(str(entry["subject"]), str(entry["commit"])) for entry in item.get("commits") or ()}
        new = sorted(wanted - set(seen.answered))
        if new:
            repository.require([base, *(commit for _, commit in new)])
        seen.answered = {
            name: seen.answered[name] if name in seen.answered else repository.is_ancestor(name[1], base)
            for name in sorted(wanted)
        }
        facts = [Fact(f"project/{project}/base.commit", base)]
        facts += [
            # Without the base while it is not merged: every merge of another request would tell it again about all.
            Fact(
                f"{subject}/git.merged",
                merged,
                basis=commit,
                reason=f"compared with {base}" if merged else "",
            )
            for (subject, commit), merged in seen.answered.items()
        ]
        collisions = self._collisions.find(item, repository, base)
        if collisions:
            facts.append(Fact(f"repository/{project}/collision.open", collisions[0], basis=collisions[1]))
        return facts + _moved_base(project, repository, str(item.get("base_commit") or ""), base)


def _moved_base(project: str, repository: Repository, known: str, base: str) -> list[Fact]:
    """Return what changed since the commit the coordinator knows. Nothing when the branch was rewritten instead."""
    if known in ("", base):
        return []
    repository.require([base])
    if not repository.contains(base, known):
        return []
    files = repository.changed_files(base, [known])[:_MOST_FILES]
    return [Fact(f"project/{project}/base.files", files, basis=base)]


@dataclass(frozen=True)
class WatchedAgent:
    subject: str
    key: str
    tree: Path


def agent_advice(guard: LoopGuard, agents: Sequence[WatchedAgent]) -> list[Fact]:
    """Ask the loop guard about each builder that is running."""
    facts = []
    for agent in agents:
        verdict = guard.check(Event(task=agent.subject, session=agent.key), agent.tree)
        advice = _ADVICE.get(verdict.action, "continue")
        key = f"{agent.subject}/agent.advice"
        facts.append(Fact(key, advice, basis=agent.key, reason=verdict.reason, expires=True))
    return facts
