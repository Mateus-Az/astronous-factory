"""Where a job could run, best place first. Pure: it offers, the engine takes the first offer with room.

`model_policy` picks provider, account, model and effort. A task keeps its account, because the provider's prompt
cache belongs to it; a new task goes to the account with the lowest projected use.
"""

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from functools import cached_property
from typing import Any

from astronous.config.model import Account, Project, Provider, Resources
from astronous.coordinator.capacity import FACTORY, Fleet
from astronous.coordinator.specs import find_gate
from astronous.engine.facts import Fact
from astronous.routing.model_policy import Account as PolicyAccount
from astronous.routing.model_policy import Policy, Request, choose
from astronous.routing.model_policy.chooser import RUN

AGENT = "agent"
"""Capacity name that one agent takes one of, on machines that declare it."""

OFFERS_KEPT = 10

Offer = dict[str, Any]
"""`id`, `machine`, `uses`, and for an agent `account`, `provider`, `model` and `effort`."""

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

    def for_command(self, project: Project, job: str, used: Mapping[str, int]) -> Fact:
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
        offers = [{"id": name, "machine": name, "uses": self._uses(name, uses)} for name in machines]
        return self._fact(offers, used, "")

    def has_room(self, uses: Mapping[str, int], used: Mapping[str, int]) -> bool:
        return all(used.get(name, 0) + count <= self.limits.get(name, 0) for name, count in uses.items())

    def count_places(self, offers: Fact, used: Mapping[str, int]) -> int:
        """Estimate how many jobs the offers could still take; never too low."""
        places: dict[str, int] = {}
        shared = None
        for offer in offers.value if isinstance(offers.value, list) else ():
            rooms = {
                name: (self.limits.get(name, 0) - used.get(name, 0)) // count
                for name, count in offer["uses"].items()
                if count
            }
            common = [room for name, room in rooms.items() if name == FACTORY or name.startswith("project:")]
            shared = min(common) if common else None
            places[offer["machine"]] = max(places.get(offer["machine"], 0), min(rooms.values(), default=1))
        total = sum(places.values())
        return max(min(total, shared) if shared is not None else total, 0)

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
        available = {name: self._accounts_of(name, used) for name in self.policy.provider_priority}
        available |= {name: self._accounts_of(name, used) for name in configuration.providers}
        request = Request(
            kind=task.profile,
            role=task.role,
            risk=task.risk or None,
            task_id=task.subject,
            attempt=task.attempt,
            project=task.project,
            account=task.account or None,
        )
        decision = choose(request, self.policy, (), available)
        provider = configuration.providers.get(decision.provider)
        if provider and decision.model in provider.models and decision.account:
            accounts = self._alternatives(task, decision.account, available[provider.name])
            return (Choice(provider, decision.model, decision.effort, accounts),), ""
        if decision.action != RUN and decision.rules:
            # A person fixed the provider for this kind of work; no other one may take it.
            return (), f"{decision.reason}; {self._closed_accounts()}"
        return self._unlisted_choices(task, decision.effort, available)

    def _unlisted_choices(
        self, task: Task, effort: str, available: Mapping[str, tuple[PolicyAccount, ...]]
    ) -> tuple[tuple[Choice, ...], str]:
        """Use the first model of each provider, when the policy names none that is configured."""
        providers = self.fleet.configuration.providers.values()
        choices = []
        for provider in sorted(providers, key=lambda item: (self.policy.provider_rank(item.name), item.name)):
            open_accounts = [account for account in available[provider.name] if account.available]
            if open_accounts:
                best = min(open_accounts, key=lambda account: (self._projected(account), account.name))
                accounts = self._alternatives(task, best.name, available[provider.name])
                choices.append(Choice(provider, provider.models[0], effort, accounts))
        own = [choice for choice in choices if choice.accounts == (task.account,)]
        return tuple(own or choices), "" if choices else self._closed_accounts()

    def _alternatives(self, task: Task, first: str, accounts: Iterable[PolicyAccount]) -> tuple[str, ...]:
        """Return the chosen account and, unless the task belongs to it, the others by projected use."""
        usable = [account for account in accounts if account.available]
        if task.account in {account.name for account in usable}:
            return (task.account,)
        others = sorted(usable, key=lambda account: (self._projected(account), account.name))
        return (first, *(account.name for account in others if account.name != first))

    def _projected(self, account: PolicyAccount) -> float:
        return account.used + account.running * self.policy.expected_use_per_task

    def _accounts_of(self, provider: str, used: Mapping[str, int]) -> tuple[PolicyAccount, ...]:
        """Describe the accounts of a provider; one that is not configured gets a closed one, or it would look free."""
        accounts = [item for item in self.fleet.configuration.accounts.values() if item.provider == provider]
        if not accounts:
            return (PolicyAccount("none", available=False),)
        return tuple(self._describe(account, used) for account in accounts)

    def _describe(self, account: Account, used: Mapping[str, int]) -> PolicyAccount:
        status = self.fleet.accounts.get(account.name)
        return PolicyAccount(
            name=account.name,
            available=not self.fleet.account_obstacle(account.name),
            used=(status.used_percent if status else None) or 0.0,
            running=used.get(f"account:{account.name}", 0),
            recent=self.recent.get(account.name, ()),
        )

    def _closed_accounts(self) -> str:
        names = sorted(self.fleet.configuration.accounts)
        reasons = [f"{name}: {self.fleet.account_obstacle(name)}" for name in names]
        return f"no account takes work ({'; '.join(reasons)})"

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


def _agent_offer(task: Task, choice: Choice, account: str, machine: str, uses: Mapping[str, int]) -> Offer:
    pools = (FACTORY, f"project:{task.project}", f"provider:{choice.provider.name}", f"account:{account}")
    return {
        "id": f"{machine}/{account}/{choice.model}",
        "machine": machine,
        "account": account,
        "provider": choice.provider.name,
        "model": choice.model,
        "effort": choice.effort,
        "uses": {**dict.fromkeys(pools, 1), **uses},
    }
