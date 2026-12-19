"""Keeps prepared copies ahead of demand, hands each to one agent, and takes it back.

A copy serves one agent and is deleted afterwards. It is never cleaned for the next one, because what an agent may
have left behind cannot be listed.
"""

from collections.abc import Collection
from contextlib import suppress
from dataclasses import replace
from pathlib import Path

from astronous.execution.workspaces import checkout
from astronous.execution.workspaces.environment import SharedCaches, private_environment
from astronous.execution.workspaces.filling import Filler
from astronous.execution.workspaces.inventory import Inventory, space_for
from astronous.execution.workspaces.key import compute_key
from astronous.execution.workspaces.model import (
    Copy,
    HeldError,
    LeaseError,
    Ports,
    Project,
    Recovered,
    Request,
    Returned,
    Settings,
    Start,
    State,
    Template,
    Warmed,
    Workspace,
)
from astronous.execution.workspaces.savings import SavingsFile
from astronous.execution.workspaces.store import Claim, Store
from astronous.execution.workspaces.warming import Warmer


class Pool:
    """Safe to use from several threads and processes on the same root."""

    def __init__(self, root: Path, settings: Settings, ports: Ports) -> None:
        # Links in the path would make the folders name themselves in two ways.
        root.mkdir(parents=True, exist_ok=True)
        self.store = Store(root.resolve(), ports.new_id)
        self.savings = SavingsFile(self.store.root / "savings.json")
        self._settings = settings
        self._ports = ports
        self._inventory = Inventory(self.store, settings.limits)
        self._filler = Filler(self.store, ports, settings.limits)
        self._warmer = Warmer(self.store, self._inventory, self._filler, ports, settings.retry_after_s)

    def has_template(self, project: Project, commit: str) -> bool:
        """Tell whether a copy of this commit would share the content of a template."""
        key = compute_key(project, commit, self._ports.run)
        with self.store.lock():
            return key in self.store.templates()

    def warm(self, project: Project, commit: str, ready: int | None = None) -> Warmed:
        """Build the template of the project's base when needed, and prepare copies of it ahead of demand.

        `ready` replaces the number of waiting copies of the project; with 0 only the template is built.
        The prepare commands run with the shared caches, so `commit` must come from the base, never from an agent.

        Raises:
            ConfigError: A key file pattern finds nothing.
            WorkspaceError: Git or a prepare command failed. The commands wait `retry_after` before they run again.
        """
        return self._warmer.warm(project if ready is None else replace(project, ready=ready), commit)

    def lease(self, request: Request) -> Workspace:
        """Give a copy at a commit to a holder. The same holder gets the same copy again, untouched.

        Raises:
            LeaseError: The holder has another copy, or its copy is being prepared or returned right now.
            NoRoomError: The limits are reached and nothing unused is left.
            WorkspaceError: Git failed, for example because the commit is not in the repository.
        """
        began = self._ports.timer()
        key = compute_key(request.project, request.commit, self._ports.run)
        with self.store.lock():
            held = self._inventory.held_by(request.holder)
            if held:
                return self._again(held, request)
            copy, claim, template = self._take(request, key)
        try:
            copy = self._fill(copy, request, template)
            self._deliver(copy, claim, self._ports.timer() - began, template)
        except BaseException:
            self._inventory.drop(copy, claim)
            raise
        finally:
            claim.end()
        return self._describe(copy, request.project, self._ports.timer() - began)

    def find(self, holder: str) -> Path | None:
        """Return the tree a holder has, for example to resume a session in it."""
        with self.store.lock():
            held = self._inventory.held_by(holder)
        return self.store.tree(held) if held and held.state is State.LEASED else None

    def renew(self, holders: Collection[str]) -> frozenset[str]:
        """Extend the leases of many holders at once. Returns those that still have theirs."""
        wanted, renewed = frozenset(holders), set()
        with self.store.lock():
            now = self._ports.clock()
            for copy in self.store.copies():
                if copy.state is State.LEASED and copy.holder in wanted:
                    self.store.save(replace(copy, used_at=now, expires_at=now + self._settings.lease_s))
                    renewed.add(copy.holder)
        return frozenset(renewed)

    def release(self, holder: str) -> Returned:
        """Take a copy back. It is deleted, unless it has work that is not in the project's repository.

        Raises:
            LeaseError: The holder has no copy.
        """
        with self.store.lock():
            held = self._inventory.held_by(holder)
            if held is None or held.state is not State.LEASED:
                raise LeaseError(f"{holder} has no workspace to return")
            held, claim = self._mark_returning(held)
        returned = self._settle(held, claim)
        self.store.empty_trash()
        return returned

    def discard(self, name: str) -> bool:
        """Delete the copy of a holder, or a kept copy by its id, with everything in it. Returns False if none fits.

        For agents that only read, and for a person who saw what was kept.
        """
        with self.store.lock():
            for copy in self.store.copies():
                named = copy.state is State.LEASED and copy.holder == name
                if named or (copy.state is State.KEPT and copy.id == name):
                    self.store.discard(self.store.folder(copy.id))
                    break
            else:
                return False
        self.store.empty_trash()
        return True

    def recover(self) -> Recovered:
        """Finish what dead processes left, and take back copies whose lease ended. Reads only the disk.

        What a program still holds stays as it is until the next run, and stops nothing else.
        """
        removed, returning, settled = [], [], []
        with self.store.lock():
            now = self._ports.clock()
            for folder in (*self.store.abandoned_buildings(), *self.store.damaged_templates()):
                with suppress(HeldError):
                    self.store.discard(folder)
                    removed.append(folder.name)
            for copy in self.store.copies():
                if copy.state is State.BUILDING and not self.store.is_busy(copy.id):
                    with suppress(HeldError):
                        self.store.discard(self.store.folder(copy.id))
                        removed.append(copy.id)
                ended = copy.state is State.LEASED and copy.expires_at <= now
                if (ended or copy.state is State.RETURNING) and not self.store.is_busy(copy.id):
                    returning.append(self._mark_returning(copy))
        for copy, claim in returning:
            with suppress(HeldError):
                settled.append(self._settle(copy, claim))
        self.store.empty_trash()
        removed += [item.id for item in settled if not item.kept]
        return Recovered(tuple(sorted(removed)), tuple(item.id for item in settled if item.kept))

    def _again(self, held: Copy, request: Request) -> Workspace:
        if held.state is not State.LEASED:
            raise LeaseError(
                f"the workspace of {request.holder} is being prepared or returned; ask again later"
            )
        if held.project != request.project.name:
            raise LeaseError(f"{request.holder} already has a workspace of {held.project}; return it first")
        return self._describe(held, request.project, 0)

    def _take(self, request: Request, key: str) -> tuple[Copy, Claim, Template | None]:
        """Reserve a ready copy, or an empty folder to fill. The caller holds the lock."""
        templates = self.store.templates()
        template = templates.get(key)
        ready = self._inventory.ready(request.project, key)
        if ready:
            chosen = min(ready, key=lambda copy: copy.commit != request.commit)
            copy = replace(chosen, state=State.BUILDING, holder=request.holder, start=Start.READY)
            claim = self.store.claim(copy.id)
            self.store.save(copy)
            return copy, claim, template
        if template:
            self.store.save_template(replace(template, used_at=self._ports.clock()))
        self._inventory.make_room(space_for(template), {key})
        start = Start.COPIED if template else Start.ALONE
        new = Copy(
            "",
            request.project.name,
            State.BUILDING,
            str(request.project.repository),
            key,
            "",
            request.holder,
            start,
        )
        copy, claim = self.store.add(new)
        return copy, claim, template

    def _fill(self, copy: Copy, request: Request, template: Template | None) -> Copy:
        tree = self.store.tree(copy)
        if copy.start == Start.ALONE:
            problem = self._filler.prepare_alone(request.project, request.commit, tree)
            return replace(copy, commit=request.commit, problem=problem)
        if copy.start == Start.COPIED and template:
            copy = replace(copy, bytes=self._filler.copy_template(template, tree))
        if copy.commit != request.commit:
            checkout.move(tree, request.commit)
        return replace(copy, commit=request.commit)

    def _deliver(self, copy: Copy, claim: Claim, seconds: float, template: Template | None) -> None:
        with self.store.lock():
            now = self._ports.clock()
            lasts = self._settings.lease_s
            self.store.save(replace(copy, state=State.LEASED, used_at=now, expires_at=now + lasts))
            self.savings.add(
                copy.project, Start(copy.start), seconds, template.seconds if template else seconds
            )
            # Inside the lock, or the holder could be refused when it returns the copy at once.
            claim.end()

    def _describe(self, copy: Copy, project: Project, seconds: float) -> Workspace:
        folder = self.store.folder(copy.id)
        shared = SharedCaches(self.store.root / "caches", project).for_agent()
        return Workspace(
            id=copy.id,
            path=self.store.tree(copy),
            start=Start(copy.start),
            seconds=seconds,
            environment={**project.environment, **private_environment(project, folder), **shared},
            read_only=tuple(Path(place) for place in shared.values()),
            problem=copy.problem,
        )

    def _mark_returning(self, copy: Copy) -> tuple[Copy, Claim]:
        claim = self.store.claim(copy.id)
        marked = replace(copy, state=State.RETURNING)
        self.store.save(marked)
        return marked, claim

    def _settle(self, copy: Copy, claim: Claim) -> Returned:
        try:
            folder = self.store.folder(copy.id)
            reason = checkout.unpublished_work(self.store.tree(copy), Path(copy.repository))
            with self.store.lock():
                if reason:
                    self.store.save(replace(copy, state=State.KEPT, reason=reason))
                else:
                    claim.end()
                    self.store.discard(folder)
        finally:
            claim.end()
        return Returned(copy.id, reason)
