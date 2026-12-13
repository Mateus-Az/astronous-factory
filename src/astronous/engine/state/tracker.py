"""Joins the pure rules with Git, the store, the clock and the workers. Holds no rule of its own."""

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path

from astronous.common.clock import Clock
from astronous.common.errors import StateError
from astronous.engine.state.executions import (
    Failure,
    finish_execution,
    lost_roles,
    recover,
    start_execution,
)
from astronous.engine.state.git import Repository, Tip
from astronous.engine.state.model import Branch, Execution, ExecutionStatus, Facts, Request
from astronous.engine.state.queue import Dependencies, QueueItem, find_blocker, list_queue
from astronous.engine.state.settings import Settings
from astronous.engine.state.store import Problem, RequestStore
from astronous.engine.state.transitions import Order, fail_execution, follow_git, transition

MAX_ATTEMPTS = 100
"""Writers that lose a race read again; this only stops a writer that never lets others in."""


@dataclass(frozen=True)
class NewRequest:
    id: str
    title: str = ""
    branch: str = ""
    depends_on: tuple[str, ...] = ()
    risk: str = ""
    areas: tuple[str, ...] = ()
    repository: str = ""
    base_ref: str = ""


@dataclass(frozen=True)
class Change:
    id: str
    source: str
    to: str
    reason: str


@dataclass(frozen=True)
class Lost:
    """An execution whose worker is gone, with what is needed to reopen it instead of starting over."""

    id: str
    role: str
    stage: str
    session: str
    worktree: str


class Tracker:
    """The one entry point for changing requests.

    `is_alive` answers whether the worker behind an execution handle still works. Every method that changes a
    request raises `StateError` and stores nothing when the change is not allowed.
    """

    def __init__(
        self, settings: Settings, store: RequestStore, clock: Clock, is_alive: Callable[[str], bool]
    ) -> None:
        self._settings = settings
        self._store = store
        self._clock = clock
        self._is_alive = is_alive

    def create(self, new: NewRequest) -> Request:
        """Store a request in the first stage. Its branch may not exist yet; the base must."""
        name = new.branch or self._settings.branch_template.replace("{id}", new.id)
        now = self._clock()
        request = Request(
            id=new.id,
            stage=self._settings.roles.initial,
            branch=Branch(name),
            title=new.title,
            since=now,
            evidence_after=now,
            depends_on=new.depends_on,
            risk=new.risk,
            areas=new.areas,
            repository=new.repository,
            base_ref=new.base_ref,
        )
        repository, base = self._location(request)
        tips = repository.tips(base, name)
        start = repository.merge_base(base, tips[name].commit) if name in tips else repository.commit(base)
        request = replace(request, branch=replace(request.branch, start_commit=start))
        request = self._observe(request, tips)
        self._store.create(request)
        return request

    def move(self, request_id: str, order: Order) -> Request:
        def change(request: Request) -> Request:
            repository, base = self._location(request)
            observed = self._observe(request, repository.tips(base, request.branch.name))
            blocker = find_blocker(self._settings, request, self._dependencies([request]))
            facts = replace(
                self._facts([request]),
                commit_changed=observed.branch.commit != request.branch.commit,
                blocker=blocker.reason if blocker else "",
            )
            return transition(self._settings, observed, order, facts)

        return self._update(request_id, change)

    def start(self, request_id: str, execution: Execution) -> Request:
        def change(request: Request) -> Request:
            facts = self._facts([request])
            alive = facts.alive | self._alive([execution.handle])
            return start_execution(self._settings, request, execution, replace(facts, alive=alive))

        return self._update(request_id, change)

    def finish(self, request_id: str, role: str) -> Request:
        return self._update(
            request_id,
            lambda request: finish_execution(self._settings, request, role, self._facts([request])),
        )

    def fail(self, request_id: str, failure: Failure) -> Request:
        return self._update(
            request_id,
            lambda request: fail_execution(self._settings, request, failure, self._facts([request])),
        )

    def recover(self) -> tuple[list[Lost], list[Problem]]:
        """Call it after a crash or restart, before anything else acts."""
        requests, problems = self._load_open()
        alive = self._facts(requests.values()).alive
        lost: list[Lost] = []
        for request in requests.values():
            if not lost_roles(request, alive):
                continue
            try:
                lost += self._recover(request.id)
            except StateError as error:
                problems.append(Problem(request.id, str(error)))
        return lost, problems

    def reconcile(self) -> tuple[list[Change], list[Problem]]:
        """Bring every open request in line with Git: two Git processes per repository, more per change."""
        requests, problems = self._load_open()
        groups: dict[tuple[str, str], list[Request]] = {}
        for request in requests.values():
            groups.setdefault(self._names(request), []).append(request)
        changes: list[Change] = []
        for group in groups.values():
            repository, base = self._location(group[0])
            try:
                tips = repository.tips(base)
            except StateError as error:
                problems += [Problem(request.id, str(error)) for request in group]
                continue
            for request in group:
                try:
                    changes += self._follow(request, tips)
                except StateError as error:
                    problems.append(Problem(request.id, str(error)))
        return changes, problems

    def queue(self) -> tuple[list[QueueItem], list[Problem]]:
        """Reconcile, then list every open request, oldest first."""
        _, problems = self.reconcile()
        requests, unreadable = self._load_open()
        dependencies = self._dependencies(requests.values())
        items = list_queue(self._settings, requests, dependencies, self._facts(requests.values()))
        return items, unreadable + [problem for problem in problems if problem not in unreadable]

    def _recover(self, request_id: str) -> list[Lost]:
        """Recover one request; return only what this call marked, so that no session is reopened twice."""
        lost: list[Lost] = []

        def change(current: Request) -> Request:
            facts = self._facts([current])
            roles = [(role, current.executions[role]) for role in lost_roles(current, facts.alive)]
            lost[:] = [Lost(current.id, role, current.stage, it.session, it.worktree) for role, it in roles]
            return recover(current, facts)

        self._update(request_id, change)
        return lost

    def _follow(self, request: Request, tips: Mapping[str, Tip]) -> list[Change]:
        def change(current: Request) -> Request:
            # `tips` is older than a commit that another writer stored meanwhile, so it says nothing about it.
            is_newer = current.branch.commit != request.branch.commit
            if is_newer or current.stage in self._settings.roles.terminal:
                return current
            observed = self._refresh(current, tips)
            changed = observed.branch.commit != current.branch.commit
            return follow_git(self._settings, observed, Facts(self._clock(), commit_changed=changed))

        updated = self._update(request.id, change)
        if updated.stage == request.stage:
            return []
        return [Change(request.id, request.stage, updated.stage, updated.reason)]

    def _refresh(self, request: Request, tips: Mapping[str, Tip]) -> Request:
        """Ask Git for proof only when the branch moved or the base took some of its commits."""
        branch = request.branch
        tip = self._tip(request, tips)
        if not tip:
            return request
        # With only merge commits outside, the answer depends on the content of the base, not on these numbers.
        settled = branch.merged or branch.missing or not branch.ahead
        if settled and (tip.commit, tip.ahead) == (branch.commit, branch.ahead):
            return request
        return self._observe(request, tips)

    def _observe(self, request: Request, tips: Mapping[str, Tip]) -> Request:
        """Return the request with what Git says about its branch now."""
        repository, base = self._location(request)
        branch = request.branch
        tip = self._tip(request, tips)
        if tip:
            branch = replace(branch, commit=tip.commit, ahead=tip.ahead)
        proof = repository.prove(base, branch)
        branch = replace(
            branch,
            work_commit=branch.commit if proof.missing else branch.work_commit,
            missing=proof.missing,
            merged=proof.merged,
            merge_reason=proof.reason,
        )
        return replace(request, branch=branch)

    def _tip(self, request: Request, tips: Mapping[str, Tip]) -> Tip | None:
        branch = request.branch
        if branch.name in tips or not branch.commit:
            return tips.get(branch.name)
        # The branch was deleted, as often happens after a merge: the last commit seen still counts.
        repository, base = self._location(request)
        return Tip(branch.commit, repository.ahead(base, branch.commit))

    def _update(self, request_id: str, change: Callable[[Request], Request]) -> Request:
        """Apply `change` to the newest record. It may run again if another writer gets there first."""
        for _ in range(MAX_ATTEMPTS):
            seen = self._store.load(request_id)
            self._require_known_stage(seen)
            changed = change(seen)
            closed = changed.stage in self._settings.roles.terminal
            if changed == seen:
                if closed:
                    # A crash between writing the last record and moving its file leaves an ended request among the open.
                    self._store.replace(seen, changed, closed=True)
                return changed
            if self._store.replace(seen, changed, closed=closed):
                return changed
        raise StateError(f"request {request_id} changed {MAX_ATTEMPTS} times while being updated; try again")

    def _load_open(self) -> tuple[dict[str, Request], list[Problem]]:
        """Return the open requests this configuration can handle, and a problem for each of the others."""
        loaded, problems = self._store.load_open()
        requests = {}
        for name, request in loaded.items():
            try:
                self._require_known_stage(request)
                requests[name] = request
            except StateError as error:
                problems.append(Problem(name, str(error)))
        return requests, problems

    def _require_known_stage(self, request: Request) -> None:
        if request.stage not in self._settings.stages:
            raise StateError(
                f"{request.id} is in stage {request.stage}, which the configuration does not have; "
                "bring the stage back until the request leaves it"
            )

    def _facts(self, requests: Iterable[Request]) -> Facts:
        handles = (
            execution.handle
            for request in requests
            for execution in request.executions.values()
            if execution.status == ExecutionStatus.RUNNING
        )
        return Facts(self._clock(), self._alive(handles))

    def _alive(self, handles: Iterable[str]) -> frozenset[str]:
        return frozenset(handle for handle in handles if self._is_alive(handle))

    def _dependencies(self, requests: Iterable[Request]) -> Dependencies:
        found: dict[str, Request] = {}
        unreadable: set[str] = set()
        for name in {name for request in requests for name in request.depends_on}:
            try:
                dependency = self._store.find(name)
            except StateError:
                unreadable.add(name)
                continue
            if dependency:
                found[name] = dependency
        return Dependencies(found, unreadable)

    def _names(self, request: Request) -> tuple[str, str]:
        return request.repository or self._settings.repository, request.base_ref or self._settings.base_ref

    def _location(self, request: Request) -> tuple[Repository, str]:
        path, base = self._names(request)
        return Repository(Path(path).expanduser()), base
