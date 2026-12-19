"""The pool on disk: one folder per template and per copy, each with its record. The disk is the only memory.

Records change only under `lock`. A folder being filled is claimed by a kernel lock, which a crash releases. Nothing
outside the root is ever written or removed.
"""

import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

from astronous.common.errors import StateError
from astronous.common.files import exclusive_lock, read_json, write_json
from astronous.common.locks import try_lock
from astronous.common.trees import HELD_FILE_PAUSES_S, remove_tree
from astronous.execution.workspaces.model import Copy, HeldError, State, Template

_COPY, _TEMPLATE = "copy.json", "template.json"
TEMPLATE_TREE = "tree"
"""Nobody works in a template, so all of them use one name."""


class Claim:
    """Proof that a live process works on a folder. The kernel ends it when the process dies."""

    def __init__(self, path: Path) -> None:
        """Raises `BlockingIOError` when another claim is open."""
        path.parent.mkdir(parents=True, exist_ok=True)
        self._stream = path.open("a")
        try:
            try_lock(self._stream)
        except BlockingIOError:
            self._stream.close()
            raise

    def end(self) -> None:
        self._stream.close()


@contextmanager
def claimed(path: Path) -> Iterator[bool]:
    """Hold a claim for the block; gives False when another process has it."""
    try:
        claim = Claim(path)
    except BlockingIOError:
        yield False
        return
    try:
        yield True
    finally:
        claim.end()


class Store:
    def __init__(self, root: Path, new_id: Callable[[], str]) -> None:
        self.root = root
        self._new_id = new_id
        for name in ("copies", "templates", "building", "trash"):
            (root / name).mkdir(parents=True, exist_ok=True)

    def lock(self) -> AbstractContextManager[None]:
        """Hold it only to read and change records, never while files are copied or commands run."""
        return exclusive_lock(self.root / "pool.lock")

    def project_lock(self, project: str) -> Path:
        return self.root / "locks" / project

    def folder(self, copy_id: str) -> Path:
        return self.root / "copies" / copy_id

    def tree(self, copy: Copy) -> Path:
        """Return the working folder of a copy. Tools take its name as an identity, so no two in use share one."""
        return self.folder(copy.id) / copy.tree

    def template_tree(self, key: str) -> Path:
        return self.template_folder(key) / TEMPLATE_TREE

    def template_folder(self, key: str) -> Path:
        return self.root / "templates" / key

    def add(self, copy: Copy) -> tuple[Copy, Claim]:
        """Create the folder of a copy, claimed by this process. The caller holds the lock and gives no id."""
        name = self._new_id()
        record = replace(copy, id=name, tree=f"{copy.project}-{name[:8]}")
        self.folder(record.id).mkdir()
        claim = self.claim(record.id)
        self.save(record)
        return record, claim

    def claim(self, copy_id: str) -> Claim:
        return Claim(self.folder(copy_id) / "busy")

    def is_busy(self, copy_id: str) -> bool:
        try:
            self.claim(copy_id).end()
        except BlockingIOError:
            return True
        return False

    def save(self, copy: Copy) -> None:
        _when_free(lambda: write_json(self.folder(copy.id) / _COPY, asdict(copy)))

    def copies(self) -> tuple[Copy, ...]:
        """Return every copy, in the order of their ids. One with a damaged record counts as kept."""
        return tuple(self._read_copy(path) for path in sorted((self.root / "copies").iterdir()))

    def templates(self) -> dict[str, Template]:
        """Return the usable templates. One with a damaged record is left out; it can be built again."""
        found = {}
        for path in sorted((self.root / "templates").iterdir()):
            try:
                found[path.name] = Template(**_mapping(path / _TEMPLATE))
            except (StateError, TypeError):
                continue
        return found

    def save_template(self, template: Template, folder: Path | None = None) -> None:
        path = (folder or self.template_folder(template.key)) / _TEMPLATE
        _when_free(lambda: write_json(path, asdict(template)))

    def new_building(self) -> tuple[Path, Claim]:
        """Create a folder for a template. It moves to its final place only when complete."""
        folder = self.root / "building" / self._new_id()
        with self.lock():
            return folder, Claim(folder / "busy")

    def abandoned_buildings(self) -> tuple[Path, ...]:
        """Return the template folders whose process died. The caller holds the lock."""
        return tuple(path for path in sorted((self.root / "building").iterdir()) if _is_free(path / "busy"))

    def damaged_templates(self) -> tuple[Path, ...]:
        known = self.templates()
        return tuple(path for path in sorted((self.root / "templates").iterdir()) if path.name not in known)

    def discard(self, folder: Path) -> None:
        """Take a folder out of the pool in one step. `empty_trash` deletes it, without the lock.

        No file inside may be open: Windows moves no folder that holds one, so a claim on it ends first.
        """
        if not folder.exists():
            return
        if not folder.is_symlink():
            folder.chmod(0o700)  # Without write permission a folder cannot move.
        self.move(folder, self.root / "trash" / f"{folder.name}-{self._new_id()}")

    def move(self, folder: Path, place: Path) -> None:
        """Give a folder another place in the pool, in one step."""
        _when_free(lambda: folder.rename(place))

    def empty_trash(self) -> int:
        """Delete what was discarded. Returns how many folders could not be deleted yet."""
        return sum(not remove_tree(path) for path in sorted((self.root / "trash").iterdir()))

    def _read_copy(self, folder: Path) -> Copy:
        path = folder / _COPY
        if not path.exists():
            # The process died between creating the folder and its record, so nobody received it.
            return Copy(folder.name, "", State.BUILDING)
        try:
            values = _mapping(path)
            return Copy(**{**values, "id": folder.name, "state": State(values["state"])})
        except (StateError, TypeError, ValueError, KeyError) as error:
            return Copy(folder.name, "", State.KEPT, reason=f"its record is damaged: {error}")


def _mapping(path: Path) -> Mapping[str, Any]:
    value = read_json(path)
    if not isinstance(value, dict):
        raise StateError(f"{path} is missing or is not a record")
    return value


def _when_free(change: Callable[[], object]) -> None:
    """Make a change, again after each pause while a program holds a file of it, which only Windows refuses.

    Raises:
        HeldError: It is still held after the last pause.
    """
    for pause in HELD_FILE_PAUSES_S:
        try:
            change()
            return
        except PermissionError:
            time.sleep(pause)
    try:
        change()
    except PermissionError as error:
        raise HeldError(f"a program still uses the pool: {error}; end it and try again") from error


def _is_free(path: Path) -> bool:
    with claimed(path) as free:
        return free
