"""Reads what the pool has and makes room in it. Callers hold the pool's lock, except where a method says so."""

import shutil

from astronous.execution.workspaces.model import Copy, Limits, NoRoomError, Project, State, Template
from astronous.execution.workspaces.room import Use, choose_removals, find_unused
from astronous.execution.workspaces.store import Claim, Store

_HELD = (State.BUILDING, State.LEASED, State.RETURNING)


class Inventory:
    def __init__(self, store: Store, limits: Limits) -> None:
        self._store = store
        self._limits = limits

    def held_by(self, holder: str) -> Copy | None:
        """Return the copy a holder has, in whatever stage it is."""
        found = (copy for copy in self._store.copies() if copy.holder == holder and copy.state in _HELD)
        return next(found, None)

    def ready(self, project: Project, key: str) -> list[Copy]:
        """Return the ready copies of a template, the one waiting longest first, without those of no unique name."""
        found = [
            copy
            for copy in self._store.copies()
            if (copy.state, copy.project, copy.key) == (State.READY, project.name, key)
            and copy.tree != Copy.tree
        ]
        return sorted(found, key=lambda copy: (copy.used_at, copy.id))

    def current_keys(self) -> set[str]:
        """Return the newest template key of each project; what is prepared for another one never removes these."""
        newest: dict[str, Template] = {}
        for item in self._store.templates().values():
            best = newest.get(item.project)
            if best is None or (item.current_at, item.key) > (best.current_at, best.key):
                newest[item.project] = item
        return {item.key for item in newest.values()}

    def drop(self, copy: Copy, claim: Claim) -> None:
        """Take a copy that could not be filled out of the pool, and end its claim. Takes the lock itself."""
        with self._store.lock():
            claim.end()
            self._store.discard(self._store.folder(copy.id))

    def make_room(self, needed: Use, protected: set[str]) -> None:
        """Remove what is unused, oldest first, until `needed` fits.

        Raises:
            NoRoomError: Says what takes the space.
        """
        copies, templates = self._store.copies(), self._store.templates()
        size = sum(copy.bytes for copy in copies) + sum(item.bytes for item in templates.values())
        use = Use(len(copies), size, shutil.disk_usage(self._store.root).free)
        unused = find_unused(copies, templates, protected)
        chosen = choose_removals(use, needed, self._limits, unused)
        if chosen is None:
            kept = sum(copy.state is State.KEPT for copy in copies)
            raise NoRoomError(
                f"no room in {self._store.root}: {len(copies)} copies, {kept} of them kept for their unpublished work, "
                f"{size} bytes used and {use.free} free; raise `limits`, or look at `status` and discard what is over"
            )
        for item in chosen:
            place = self._store.template_folder(item.id) if item.is_template else self._store.folder(item.id)
            self._store.discard(place)


def space_for(template: Template | None) -> Use:
    """Return what one more copy needs: almost nothing where the file system shares content."""
    return Use(copies=1, bytes=0 if template is None or template.shares else template.bytes, free=0)
