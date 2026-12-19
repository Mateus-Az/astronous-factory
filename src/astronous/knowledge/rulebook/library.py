"""The rulebook on disk: what is in use now, and the one way to change it.

Files may be edited in any editor: what `loader` accepts of those edits is written to the journal here, so it can be undone.
"""

import os
import shutil
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from functools import partial
from pathlib import Path, PurePosixPath

from astronous.common.clock import Clock
from astronous.common.files import exclusive_lock
from astronous.common.paths import same_place
from astronous.knowledge.rulebook.folders import (
    MAX_SKILL_BYTES,
    Files,
    UnreadableError,
    read_plain,
    signature,
)
from astronous.knowledge.rulebook.history import (
    PERMISSION,
    Author,
    Entry,
    History,
    Snapshot,
    digest_of,
    last_undoable,
    write_bytes,
)
from astronous.knowledge.rulebook.loader import Loaded, Loader, Screen, snapshot_of
from astronous.knowledge.rulebook.model import Book, Item, Problem, Rule, RulebookError
from astronous.knowledge.rulebook.precedence import find_conflicts
from astronous.knowledge.rulebook.system import is_link, when_free

OUTSIDE = Author("somebody with an editor", "the file changed outside the command")
_OUTSIDE_ACTION = "edited file"


@dataclass(frozen=True)
class _Deed:
    """What the journal says about a change besides its content."""

    action: str
    author: Author
    source: str = ""
    undoes: int | None = None


class Rulebook:
    """Safe for threads and processes: changes happen under one lock, and reading never waits for an editor."""

    def __init__(self, folder: Path, state: Path, screen: Screen, clock: Clock) -> None:
        self.folder = folder
        self.state = state
        self._clock = clock
        self._history = History(state)
        self._mutex = threading.Lock()
        self.loader = Loader(folder, self._history, screen)
        self._signature: object = None
        self._book = Book()

    def current(self) -> Book:
        """Return what is in use. Costs one look at the folder when nothing changed."""
        with self._mutex:
            seen = (signature(self.folder, self._clock()), self._history.signature())
            if seen != self._signature:
                loaded = self.loader.load()
                if loaded.outside:
                    loaded = self._take_outside_edits(loaded)
                self._book = loaded.book()
                self._signature = seen
            return self._book

    def changes(self, name: str = "") -> list[Entry]:
        """Return the journal of one item, or of all, oldest first."""
        return [
            entry
            for entry in self._history.read().entries
            if not name or any(key.removeprefix(PERMISSION) == name for key in entry.items)
        ]

    def files(self, item: Item) -> Files:
        """Return the content in use of an item, checked against its digests.

        Raises:
            RulebookError: A content that was accepted is gone from the state folder.
        """
        return self._history.files(self._history.read().versions[item.key])

    def stored(self, version: Snapshot) -> Files:
        """Return the content of a version that was in use once."""
        return self._history.files(version)

    @contextmanager
    def transaction(self, action: str, author: Author, source: str = "") -> Iterator["Transaction"]:
        """Change the rulebook under the lock. Nothing is written when the block or a check raises.

        Raises:
            RulebookError: A changed item is not valid, holds a secret, or conflicts with another rule.
        """
        with self._mutex, exclusive_lock(self.state / "lock"):
            loaded = self.loader.load()
            if loaded.outside:
                self._record_outside(loaded)
                loaded = self.loader.load()
            if loaded.gone:
                # Writing one file would create the folder again, and the others would then look deleted.
                raise RulebookError(*loaded.gone)
            change = Transaction(self, loaded)
            yield change
            if change.edits or change.permissions or change.allowed_on_write:
                self._commit(change, _Deed(action, author, source, change.undoes))

    def _take_outside_edits(self, loaded: Loaded) -> Loaded:
        try:
            with exclusive_lock(self.state / "lock"):
                loaded = self.loader.load()
                if loaded.outside:
                    self._record_outside(loaded)
        except OSError as error:
            unrecorded = (
                f"the edits are in use but could not be recorded ({error.strerror}); they cannot be undone"
            )
            loaded.problems.append(Problem(str(self.state), unrecorded))
        return loaded

    def _record_outside(self, loaded: Loaded) -> None:
        self._record(loaded, loaded.outside, {}, _Deed(_OUTSIDE_ACTION, OUTSIDE))

    def _commit(self, change: "Transaction", deed: _Deed) -> None:
        loaded = change.loaded
        for key, files in change.edits.items():
            loaded.items.pop(key, None)
            if files is not None:
                loaded.items[key] = self.loader.accept(key, files)
        rules = [item for item in loaded.items.values() if isinstance(item, Rule)]
        conflicts = find_conflicts([rule for rule in rules if rule.key in change.edits], rules)
        if conflicts:
            raise RulebookError(*(str(conflict) for conflict in conflicts))
        for key, files in change.edits.items():
            self._write(files or {}, loaded.in_use.versions.get(key, {}), change.kept)
        permissions = change.permissions | {
            key: item.permission for key in change.allowed_on_write if (item := loaded.items.get(key))
        }
        self._record(loaded, change.edits, permissions, deed)

    def _write(self, files: Files, before: Snapshot, kept: list[Path]) -> None:
        for path, content in files.items():
            kept += self._set_aside(path, (before.get(path), digest_of(content)))
            write_bytes(self._inside(path), content)
        for path in before.keys() - files.keys():
            target = self._inside(path)
            kept += self._set_aside(path, (before[path],))
            when_free(partial(target.unlink, missing_ok=True))
            for folder in list(target.parents)[: len(PurePosixPath(path).parts) - 2]:
                with suppress(OSError):  # Not empty: something there is not ours to remove.
                    folder.rmdir()

    def _set_aside(self, path: str, known: tuple[str | None, ...]) -> list[Path]:
        """Keep a text that only exists on disk, such as a broken edit, before it is replaced."""
        target = self._inside(path)
        if not os.path.lexists(target):
            return []
        with suppress(UnreadableError):
            if digest_of(read_plain(target, path, MAX_SKILL_BYTES)) in known:
                return []
        kept = self.state / "replaced" / f"{path}.{int(self._clock())}"
        kept.parent.mkdir(parents=True, exist_ok=True)
        when_free(lambda: shutil.move(target, kept))
        return [kept]

    def _inside(self, path: str) -> Path:
        """Return the place of a file, refusing a folder on the way that is a link to somewhere else."""
        target = self.folder
        for part in PurePosixPath(path).parts[:-1]:
            target = target / part
            if is_link(target):
                raise RulebookError(Problem(str(target), "is a symbolic link; nothing is written through it"))
        return self.folder / path

    def _record(
        self,
        loaded: Loaded,
        edits: Mapping[str, Files | None],
        permissions: Mapping[str, str],
        deed: _Deed,
    ) -> None:
        for files in edits.values():
            for content in (files or {}).values():
                self._history.keep(content)
        versions, allowed = loaded.in_use.versions, loaded.in_use.allowed
        items: dict[str, list[Snapshot | None]] = {
            key: [versions.get(key), None if files is None else snapshot_of(files)]
            for key, files in edits.items()
        }
        for key, permission in permissions.items():
            before = allowed.get(key, "")
            items[PERMISSION + key] = [
                {"": before} if before else None,
                {"": permission} if permission else None,
            ]
        entries = loaded.in_use.entries
        number = entries[-1].number + 1 if entries else 1
        who, why = deed.author.who, deed.author.why
        self._history.append(
            Entry(number, self._clock(), who, why, deed.action, items, deed.undoes, deed.source)
        )


class Transaction:
    """What one writer sees and wants to change."""

    def __init__(self, rulebook: Rulebook, loaded: Loaded) -> None:
        self._stored = rulebook.stored
        self.loaded = loaded
        self.book = loaded.book()
        self.entries = loaded.in_use.entries
        self.edits: dict[str, Files | None] = {}
        self.permissions: dict[str, str] = {}
        self.allowed_on_write: set[str] = set()
        self.undoes: int | None = None
        self.kept: list[Path] = []
        """Where texts went that were only on disk and had to make room. Filled when the change is written."""

    def files(self, item: Item) -> Files:
        """Return the files of an item that is about to change.

        Raises:
            RulebookError: The file on disk has a problem; changing the version in use would lose what is written there.
        """
        if broken := self.loaded.broken.get(item.key):
            raise RulebookError(*broken)
        return self._stored(self.loaded.in_use.versions[item.key])

    def has(self, key: str) -> bool:
        """Tell whether the name is taken, even by a file with a problem."""
        return same_place(key) in {same_place(taken) for taken in (*self.loaded.items, *self.loaded.broken)}

    def holds(self, key: str, files: Files) -> bool:
        """Tell whether exactly this content is in use."""
        return key not in self.loaded.broken and self.loaded.in_use.versions.get(key) == snapshot_of(files)

    def write(self, key: str, files: Files) -> None:
        """Keep a new version of an item.

        Raises:
            RulebookError: Another item has this name in other letters, and this system keeps one file for both.
        """
        if self.has(key) and key not in self.loaded.items and key not in self.loaded.broken:
            raise RulebookError(f"{key} differs only in case from an item that exists; choose another name")
        self.edits[key] = files

    def allow(self, key: str) -> None:
        """Let the version of this item that the change leaves in use run its command or scripts."""
        self.allowed_on_write.add(key)

    def undo(self, name: str = "") -> Entry:
        """Take back the newest change that still stands; a broken file goes back to its last good version.

        Raises:
            RulebookError: There is nothing to undo.
        """
        for key in self.loaded.broken:
            if name in (key, key.partition("/")[2]) and key in self.loaded.in_use.versions:
                self.edits[key] = self._stored(self.loaded.in_use.versions[key])
                self.undoes = 0
                return Entry(0, 0.0, "", "", "edit that could not be used", {key: (None, None)})
        found = last_undoable(self.entries, name)
        if found is None:
            raise RulebookError(f"nothing to undo for {name}" if name else "nothing to undo")
        entry, versions = found
        for key, version in versions.items():
            if key.startswith(PERMISSION):
                self.permissions[key.removeprefix(PERMISSION)] = (version or {}).get("", "")
            else:
                self.edits[key] = None if version is None else self._stored(version)
        self.undoes = entry.number
        return entry
