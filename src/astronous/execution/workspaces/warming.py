"""Prepares templates and ready copies ahead of demand, for the base of a project only."""

from dataclasses import replace
from pathlib import Path

from astronous.common.files import read_json, write_json
from astronous.execution.workspaces import checkout
from astronous.execution.workspaces.filling import Filler
from astronous.execution.workspaces.inventory import Inventory, space_for
from astronous.execution.workspaces.key import compute_key, require_key_files
from astronous.execution.workspaces.model import (
    Copy,
    NoRoomError,
    Ports,
    PrepareError,
    Project,
    State,
    Warmed,
)
from astronous.execution.workspaces.room import Use
from astronous.execution.workspaces.store import Claim, Store, claimed


class Warmer:
    def __init__(
        self, store: Store, inventory: Inventory, filler: Filler, ports: Ports, retry_after_s: float
    ) -> None:
        self._store = store
        self._inventory = inventory
        self._filler = filler
        self._ports = ports
        self._retry_after_s = retry_after_s

    def warm(self, project: Project, commit: str) -> Warmed:
        """Build the template of the project's base when needed, and prepare copies of it ahead of demand.

        The prepare commands run with the shared caches, so `commit` must come from the base, never from an agent.

        Raises:
            ConfigError: A key file pattern finds nothing.
            WorkspaceError: Git or a prepare command failed. The commands wait `retry_after` before they run again.
        """
        with claimed(self._store.project_lock(project.name)) as mine:
            if not mine:
                return Warmed(project.name, busy=True)
            require_key_files(project, commit)
            key = compute_key(project, commit, self._ports.run)
            built = self._require_template(project, commit, key)
            self._retire_other_copies(project, key)
            for copy in self._inventory.ready(project, key):
                self._refresh(copy, commit)
            ready, missing = self._top_up(project, commit, key)
        self._store.empty_trash()
        return Warmed(project.name, built, ready, missing)

    def _require_template(self, project: Project, commit: str, key: str) -> bool:
        with self._store.lock():
            template = self._store.templates().get(key)
            if template:
                now = self._ports.clock()
                self._store.save_template(replace(template, used_at=now, current_at=now))
                return False
            self._inventory.make_room(Use(copies=0, bytes=0, free=0), self._inventory.current_keys() | {key})
        self._refuse_early_retry(project, key)
        try:
            self._filler.build_template(project, commit, key)
        except PrepareError as error:
            failure = {"key": key, "at": self._ports.clock(), "message": str(error)}
            write_json(self._failure_file(project), failure)
            raise
        self._failure_file(project).unlink(missing_ok=True)
        return True

    def _refuse_early_retry(self, project: Project, key: str) -> None:
        failure = read_json(self._failure_file(project), {})
        wait = failure.get("at", 0) + self._retry_after_s - self._ports.clock()
        if failure.get("key") == key and wait > 0:
            raise PrepareError(
                f"{failure['message']}\nIt runs again in {wait:.0f} s, or at once after {self._failure_file(project)} "
                "is removed"
            )

    def _failure_file(self, project: Project) -> Path:
        return self._store.root / "failures" / f"{project.name}.json"

    def _retire_other_copies(self, project: Project, key: str) -> None:
        with self._store.lock():
            for copy in self._store.copies():
                is_outdated = copy.key != key or copy.tree == Copy.tree
                if copy.state is State.READY and copy.project == project.name and is_outdated:
                    self._store.discard(self._store.folder(copy.id))

    def _refresh(self, stale: Copy, commit: str) -> None:
        """Move a ready copy to the current base, out of reach of agents while it moves."""
        with self._store.lock():
            now = {copy.id: copy for copy in self._store.copies()}.get(stale.id)
            if now is None or now.state is not State.READY or now.commit == commit:
                return
            claim = self._store.claim(now.id)
            copy = replace(now, state=State.BUILDING)
            self._store.save(copy)
        try:
            checkout.move(self._store.tree(copy), commit)
            self._finish(replace(copy, commit=commit), claim)
        except BaseException:
            self._inventory.drop(copy, claim)
            raise
        finally:
            claim.end()

    def _top_up(self, project: Project, commit: str, key: str) -> tuple[int, int]:
        """Fill up to the wanted number. Returns how many are ready and how many did not fit."""
        while True:
            with self._store.lock():
                ready = len(self._inventory.ready(project, key))
                template = self._store.templates().get(key)
                if ready >= project.ready or template is None:
                    return ready, max(0, project.ready - ready)
                try:
                    self._inventory.make_room(space_for(template), self._inventory.current_keys() | {key})
                except NoRoomError:
                    return ready, project.ready - ready
                copy, claim = self._store.add(
                    Copy("", project.name, State.BUILDING, str(project.repository), key, commit)
                )
            try:
                written = self._filler.copy_template(template, self._store.tree(copy))
                checkout.move(self._store.tree(copy), commit)
                self._finish(replace(copy, bytes=written), claim)
            except BaseException:
                self._inventory.drop(copy, claim)
                raise
            finally:
                claim.end()

    def _finish(self, copy: Copy, claim: Claim) -> None:
        self._ports.flush()
        with self._store.lock():
            self._store.save(replace(copy, state=State.READY, used_at=self._ports.clock()))
            # Inside the lock, or an agent could be given a copy that still looks busy.
            claim.end()
