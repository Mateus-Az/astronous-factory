"""Where a job could run, best place first. Pure: it offers, the engine takes the first offer with room.

`model_policy` picks provider, account, model and effort. A task keeps its account, because the provider's prompt
cache belongs to it; a new task goes to the account with the lowest projected use.
"""

import math
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from functools import cached_property
from typing import Any

from astronous.common.errors import ConfigError
from astronous.config.model import Account, Gate, Project, Provider, Resources
from astronous.coordinator.capacity import FACTORY, POOL, Fleet
from astronous.coordinator.specs import find_gate
from astronous.engine.facts import Fact
from astronous.routing.model_policy import Account as PolicyAccount
from astronous.routing.model_policy import Policy, Request, choose
from astronous.routing.model_policy.chooser import RUN, Decision
from astronous.routing.model_policy.rules import resolve_constraints

AGENT = "agent"
"""Capacity name that one agent takes one of, on machines that declare it."""

OFFERS_KEPT = 10

Offer = dict[str, Any]
"""`id`, `machine`, `uses`, and for an agent `account`, `provider`, `model`, `effort` and `policy`.
With a pool also `pool_machine`, and `opens_at` when it may not be taken before."""

Recent = Mapping[str, tuple[tuple[str, str, float], ...]]
"""Account to (project, role, minutes ago) of the work it did lately."""


@dataclass(frozen=True)
class Task:
    """What an agent is wanted for."""

    subject: str
    project: str
    profile: str
    role: str
    risk: str = ""
    attempt: int = 1
    account: str = ""
    """The one it already used, when there is no reason to leave it."""
    machine: str = ""


@dataclass(frozen=True)
class Choice:
    provider: Provider
    model: str
    effort: str
    accounts: tuple[str, ...]
    policy: str = ""
    """What the policy decided, which is not always what runs."""


@dataclass(frozen=True)
class Offers:
    """Builds the offers of one cycle. `used` is given with each call, because deciding changes it."""

    fleet: Fleet
    limits: Mapping[str, int]
    policy: Policy
    recent: Recent = field(default_factory=dict)

    @cached_property
    def _obstacles(self) -> dict[str, str]:
        """Machine to why it takes no work now; a machine that does is not here."""
        found = {name: self.fleet.machine_obstacle(name) for name in self.fleet.configuration.machines}
        return {name: reason for name, reason in found.items() if reason}

    def for_agent(self, task: Task, used: Mapping[str, int]) -> Fact:
        choices, reason = self._choose(task, used)
        return self._fact(self._agent_offers(task, choices, used), used, reason)

    def _agent_offers(
        self, task: Task, choices: Iterable[Choice], used: Mapping[str, int]
    ) -> Iterator[Offer]:
        for choice in choices:
            needs = {**choice.provider.uses, AGENT: 1}
            # Accounts often share their machines, and sorting them is the slowest part.
            ranked: dict[tuple[str, ...], list[str]] = {}
            for name in choice.accounts:
                allowed = self.fleet.configuration.accounts[name].machines
                if allowed not in ranked:
                    ranked[allowed] = self._machines(allowed, needs, used, task.machine)
                for machine in ranked[allowed]:
                    yield _agent_offer(task, choice, name, machine, self._uses(machine, needs))

    def for_command(
        self, project: Project, job: str, used: Mapping[str, int], since: float = -math.inf
    ) -> Fact:
        """Offer the machines for a gate. `since` is when the subject began to wait; without it no wait applies."""
        if not project.enabled:
            return Fact([], observed_at=self.fleet.now, reason=f"{project.name} is not enabled")
        gate = find_gate(self.fleet.configuration, project, job)
        uses = gate.uses if gate else {}
        names = [machine.name for machine in self.fleet.configuration.machines.values()]
        if job == "tests":
            # One environment gives the answer that counts; a green run elsewhere proved nothing about it.
            references = [name for name in names if self.fleet.configuration.machines[name].reference]
            names = references or names
        machines = self._machines(names, uses, used, "")
        if gate and gate.pool:
            return self._fact(self._pool_offers(gate, machines, used, since), used, "")
        offers = [{"id": name, "machine": name, "uses": self._uses(name, uses)} for name in machines]
        return self._fact(offers, used, "")

    def _pool_offers(
        self, gate: Gate, machines: list[str], used: Mapping[str, int], since: float
    ) -> Iterator[Offer]:
        """Offer the machines of a pool in the order a person gave, each through the workers that could reach it."""
        waits_until = -math.inf
        for item in gate.pool:
            slot = {f"{POOL}{item.name}": 1}
            away_until, has_slot = self.fleet.away_until(item.name), self.has_room(slot, used)
            opens_at = max(away_until, waits_until)
            is_closed = opens_at > self.fleet.now
            # One is enough to say why a machine takes nothing; the others would push the next machines out.
            for name in machines[:1] if is_closed or not has_slot else machines:
                offer = {
                    "id": f"{name}/{item.name}",
                    "machine": name,
                    "pool_machine": item.name,
                    "uses": {**slot, **self._uses(name, gate.uses)},
                }
                yield {**offer, "opens_at": opens_at} if is_closed else offer
            if not has_slot and not away_until:
                waits_until = max(waits_until, since + item.wait)

    def has_room(self, uses: Mapping[str, int], used: Mapping[str, int]) -> bool:
        return all(used.get(name, 0) + count <= self.limits.get(name, 0) for name, count in uses.items())

    def _fact(self, offers: Iterable[Offer], used: Mapping[str, int], reason: str) -> Fact:
        """Keep the best offers, the ones with room first; the rest would only make the journal large."""
        open_offers: list[Offer] = []
        full_offers: list[Offer] = []
        for offer in offers:
            (open_offers if self.has_room(offer["uses"], used) else full_offers).append(offer)
            if len(open_offers) == OFFERS_KEPT:
                break
        ranked = (open_offers + full_offers)[:OFFERS_KEPT]
        return Fact(
            ranked, observed_at=self.fleet.now, reason="" if ranked else reason or self._describe_machines()
        )

    def _choose(self, task: Task, used: Mapping[str, int]) -> tuple[tuple[Choice, ...], str]:
        """Return the settings allowed for a task, or why there is none now."""
        configuration = self.fleet.configuration
        allowed = self._allowed_accounts(task)
        available = {name: self._accounts_of(name, used, allowed) for name in self.policy.provider_priority}
        available |= {name: self._accounts_of(name, used, allowed) for name in configuration.providers}
        request = Request(
            kind=task.profile,
            role=task.role,
            risk=task.risk or None,
            task_id=task.subject,
            attempt=task.attempt,
            project=task.project,
            account=task.account or None,
        )
        try:
            decision = choose(request, self.policy, (), available)
        except ConfigError as error:
            # Rules that leave no model are a reason to wait that a person can read and fix.
            return (), str(error)
        if decision.providers or decision.limit:
            listed = self._listed_choices(task, decision, available)
            if listed or decision.limit:
                return listed, "" if listed else self._describe_limit(task, decision)
        provider = configuration.providers.get(decision.provider)
        if provider and decision.model in provider.models and decision.account:
            accounts = self._alternatives(task, decision.account, available[provider.name])
            return (_choice(decision, provider, decision.model, accounts),), ""
        if decision.action != RUN and decision.rules:
            # A person fixed the provider for this kind of work; no other one may take it.
            return (), "; ".join(filter(None, (decision.reason, self._closed_accounts(task))))
        return self._unlisted_choices(task, decision, available)

    def _unlisted_choices(
        self, task: Task, decision: Decision, available: Mapping[str, tuple[PolicyAccount, ...]]
    ) -> tuple[tuple[Choice, ...], str]:
        """Use the first allowed model of each provider, when the policy names none that is configured."""
        facts = {"kind": task.profile, "role": task.role, "risk": decision.risk}
        vetoes = resolve_constraints(self.policy, facts, False)
        allowed = {
            name: [model for model in provider.models if not vetoes.is_vetoed(model)]
            for name, provider in self.fleet.configuration.providers.items()
        }
        providers = self.fleet.configuration.providers.values()
        ranked = sorted(providers, key=lambda item: (self.policy.provider_rank(item.name), item.name))
        choices = [
            choice
            for provider in ranked
            if allowed[provider.name]
            and (choice := self._on(task, decision, provider, allowed[provider.name][0], available))
        ]
        if choices:
            return _own_first(task, choices), ""
        excluded = ", ".join(sorted(name for name, models in allowed.items() if not models))
        veto = f"the model policy forbids every model of {excluded} ({', '.join(decision.rules)})"
        reasons = (veto if excluded else "", self._closed_accounts(task))
        return (), "; ".join(filter(None, reasons)) or "no configured provider has an account"

    def _listed_choices(
        self, task: Task, decision: Decision, available: Mapping[str, tuple[PolicyAccount, ...]]
    ) -> tuple[Choice, ...]:
        """Offer the listed providers that have the model; after them, those a rule names as fallback."""
        configured = self.fleet.configuration.providers
        choices = [
            choice
            for name in decision.providers or (decision.provider,)
            if (provider := configured.get(name))
            and decision.model in provider.models
            and (choice := self._on(task, decision, provider, decision.model, available))
        ]
        if choices or not decision.limit:
            return _own_first(task, choices)
        facts = {"kind": task.profile, "role": task.role, "risk": decision.risk}
        vetoes = resolve_constraints(self.policy, facts, False)
        for name in decision.limit.fallback:
            provider = configured.get(name)
            models = [item for item in provider.models if not vetoes.is_vetoed(item)] if provider else []
            if provider and models:
                model = decision.model if decision.model in models else models[0]
                if choice := self._on(task, decision, provider, model, available):
                    choices.append(choice)
        return _own_first(task, choices)

    def _on(
        self,
        task: Task,
        decision: Decision,
        provider: Provider,
        model: str,
        available: Mapping[str, tuple[PolicyAccount, ...]],
    ) -> Choice | None:
        """Return the setting on one provider, or None when none of its accounts takes work."""
        open_accounts = [account for account in available[provider.name] if account.available]
        if not open_accounts:
            return None
        best = min(open_accounts, key=lambda account: (self._projected(account), account.name))
        accounts = self._alternatives(task, best.name, available[provider.name])
        return _choice(decision, provider, model, accounts)

    def _describe_limit(self, task: Task, decision: Decision) -> str:
        assert decision.limit
        names = (*(decision.providers or (decision.provider,)), *decision.limit.fallback)
        reason = (
            f"rule {', '.join(decision.limit.rules)} allows only {', '.join(names)}, "
            f"and none can take {decision.model} now"
        )
        return "; ".join(filter(None, (reason, self._closed_accounts(task))))

    def _alternatives(self, task: Task, first: str, accounts: Iterable[PolicyAccount]) -> tuple[str, ...]:
        """Return the chosen account and, unless the task belongs to it, the others by projected use."""
        usable = [account for account in accounts if account.available]
        if task.account in {account.name for account in usable}:
            return (task.account,)
        others = sorted(usable, key=lambda account: (self._projected(account), account.name))
        return (first, *(account.name for account in others if account.name != first))

    def _projected(self, account: PolicyAccount) -> float:
        return account.used + account.running * self.policy.expected_use_per_task

    def _accounts_of(
        self, provider: str, used: Mapping[str, int], allowed: tuple[str, ...]
    ) -> tuple[PolicyAccount, ...]:
        """Describe the accounts of a provider; with none that may be used it gets a closed one, or it would look free."""
        accounts = [
            item
            for item in self.fleet.configuration.accounts.values()
            if item.provider == provider and (not allowed or item.name in allowed)
        ]
        if not accounts:
            return (PolicyAccount("none", available=False),)
        return tuple(self._describe(account, used) for account in accounts)

    def _describe(self, account: Account, used: Mapping[str, int]) -> PolicyAccount:
        status = self.fleet.accounts.get(account.name)
        room = status.room if status else None
        return PolicyAccount(
            name=account.name,
            available=not self.fleet.account_obstacle(account.name),
            # Measured from its own ceiling, so that the account with the most room left comes first.
            used=0.0 if room is None else 100.0 - room,
            running=used.get(f"account:{account.name}", 0),
            recent=self.recent.get(account.name, ()),
        )

    def _allowed_accounts(self, task: Task) -> tuple[str, ...]:
        """Return the only accounts that may work on the project of a task; empty allows every one."""
        project = self.fleet.configuration.projects.get(task.project)
        return project.accounts if project else ()

    def _closed_accounts(self, task: Task) -> str:
        """Name the accounts that take no work, or return an empty text when all of them are open."""
        names = sorted(self._allowed_accounts(task) or self.fleet.configuration.accounts)
        reasons = [f"{name}: {why}" for name in names if (why := self.fleet.account_obstacle(name))]
        return f"no account takes work ({'; '.join(reasons)})" if reasons else ""

    def _describe_machines(self) -> str:
        closed = "; ".join(f"{name}: {reason}" for name, reason in sorted(self._obstacles.items()))
        return f"no machine that takes work has the capacity the job declares ({closed or 'all are open'})"

    def _machines(
        self, names: Iterable[str], uses: Resources, used: Mapping[str, int], preferred: str
    ) -> list[str]:
        """Return the open machines that could hold the job: the one it ran on, unpaid ones, the least loaded."""
        machines = self.fleet.configuration.machines
        able = [
            name
            for name in names
            if name not in self._obstacles
            and all(
                machines[name].capacity.get(item, 0) >= count for item, count in uses.items() if item != AGENT
            )
        ]
        return sorted(
            able, key=lambda name: (name != preferred, machines[name].paid, self._load(name, used), name)
        )

    def _load(self, machine: str, used: Mapping[str, int]) -> float:
        """Return the fullest resource, 1 being full."""
        resources = [
            f"machine:{machine}/{name}" for name in self.fleet.configuration.machines[machine].capacity
        ]
        return max((used.get(name, 0) / max(self.limits.get(name, 0), 1) for name in resources), default=0.0)

    def _uses(self, machine: str, uses: Resources) -> dict[str, int]:
        capacity = self.fleet.configuration.machines[machine].capacity
        return {f"machine:{machine}/{name}": count for name, count in uses.items() if name in capacity}


def _own_first(task: Task, choices: list[Choice]) -> tuple[Choice, ...]:
    """Keep a task on its own account when one of the choices has it."""
    return tuple([choice for choice in choices if choice.accounts == (task.account,)] or choices)


def _choice(decision: Decision, provider: Provider, model: str, accounts: tuple[str, ...]) -> Choice:
    decided = f"{decision.provider} {decision.model} at {decision.effort} ({decision.origin})"
    return Choice(provider, model, decision.effort, accounts, decided)


def _agent_offer(task: Task, choice: Choice, account: str, machine: str, uses: Mapping[str, int]) -> Offer:
    pools = (FACTORY, f"project:{task.project}", f"provider:{choice.provider.name}", f"account:{account}")
    return {
        "id": f"{machine}/{account}/{choice.model}",
        "machine": machine,
        "account": account,
        "provider": choice.provider.name,
        "model": choice.model,
        "effort": choice.effort,
        "policy": choice.policy,
        "uses": {**dict.fromkeys(pools, 1), **uses},
    }
