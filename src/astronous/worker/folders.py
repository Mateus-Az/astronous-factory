"""The folders of this machine's jobs: created once per job, found again after a restart, removed only when proven over.

`job.json` names the job and `done` says that its result is safe in the spool. Nothing outside `root` is ever touched.
"""

import hashlib
import shutil
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from astronous.common.clock import Clock
from astronous.common.errors import AdapterError, AstronousError
from astronous.common.files import read_json, write_json, write_text
from astronous.common.trees import remove_tree

_AGENT = "agent"


@dataclass(frozen=True)
class JobFolder:
    path: Path
    claimed: Mapping[str, Any]
    """What `claim` returned, unread: `{key, token, spec}`."""

    @property
    def token(self) -> str:
        return str(self.claimed["token"])

    @property
    def subject(self) -> str:
        return str(self._spec.get("subject", ""))

    @property
    def holds_session(self) -> bool:
        """An agent may be resumed in the tree it left."""
        return bool(self._spec.get("kind") == _AGENT)

    @property
    def _spec(self) -> Mapping[str, Any]:
        spec = self.claimed.get("spec")
        return spec if isinstance(spec, Mapping) else {}

    def begun_at(self, clock: Clock) -> float:
        """Return when the job began on `clock`, the same answer after a restart of the worker."""
        marker, now = self.path / "begun", clock()
        if marker.exists() and (moment := float(marker.read_text(encoding="ascii"))) <= now:
            return moment
        # Missing, or written before the machine restarted and its clock began again.
        write_text(marker, f"{now}")
        return now


class JobFolders:
    def __init__(self, root: Path, give_back: Callable[[Path], None] = lambda folder: None) -> None:
        self._root = root
        self._give_back = give_back
        """Returns what a folder borrowed, before it is removed."""
        self._lock = threading.Lock()
        self._open: dict[str, JobFolder] = {}
        self._done: dict[str, JobFolder] = {}
        for path in sorted(root.glob("*/job.json")):
            folder = JobFolder(path.parent, read_json(path))
            (self._done if (path.parent / "done").exists() else self._open)[folder.token] = folder

    def create(self, claimed: Mapping[str, Any]) -> JobFolder:
        """Create the folder of a job.

        Raises:
            AdapterError: The folder exists: this key was already received, and it must not run twice.
        """
        name = hashlib.sha256(str(claimed["key"]).encode()).hexdigest()[:32]
        path = self._root / name
        try:
            path.mkdir(parents=True)
        except FileExistsError as error:
            raise AdapterError(f"job {claimed['key']} was already received on this machine") from error
        folder = JobFolder(path, claimed)
        write_json(path / "job.json", claimed)
        with self._lock:
            self._open[folder.token] = folder
        return folder

    def open(self) -> tuple[JobFolder, ...]:
        with self._lock:
            return tuple(self._open.values())

    def close(self, folder: JobFolder) -> None:
        """Mark a job as over. Only an agent's tree stays, for a later session; the rest is only disk."""
        (folder.path / "done").touch()
        with self._lock:
            self._open.pop(folder.token, None)
            self._done[folder.token] = folder
        if not folder.holds_session:
            self._remove(folder)

    def leftovers(self) -> dict[str, int]:
        """Return how many finished folders each subject still has here."""
        counts: dict[str, int] = {}
        with self._lock:
            for folder in self._done.values():
                counts[folder.subject] = counts.get(folder.subject, 0) + 1
        return counts

    def remove_of(self, subject: str) -> int:
        """Remove the finished folders of a subject and return how many there were. Open jobs are never touched."""
        with self._lock:
            found = [folder for folder in self._done.values() if folder.subject == subject]
        for folder in found:
            self._remove(folder)
        return len(found)

    def _remove(self, folder: JobFolder) -> None:
        self._give_back(folder.path)
        # A tree may hold files without write permission for the owner, as some package managers leave them.
        if not remove_tree(folder.path):
            # What is left is tried once more, to name the file and the reason.
            shutil.rmtree(folder.path, onerror=_make_writable_and_retry)
        with self._lock:
            self._done.pop(folder.token, None)


class SessionTrees:
    """Remembers in which tree an agent's session worked, because some agents only resume in the same directory."""

    def __init__(self, root: Path) -> None:
        self._root = root

    def remember(self, account: str, session: str, tree: Path) -> None:
        write_text(self._path(account, session), str(tree))

    def find(self, account: str, session: str) -> Path | None:
        try:
            tree = Path(self._path(account, session).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        return tree if tree.is_dir() else None

    def _path(self, account: str, session: str) -> Path:
        return self._root / hashlib.sha256(f"{account}\0{session}".encode()).hexdigest()[:32]


def _make_writable_and_retry(function: Any, path: str, _error: Any) -> None:
    place = Path(path)
    for folder in (place.parent, place):
        if folder.is_dir() and not folder.is_symlink():
            folder.chmod(0o700)
    try:
        # FILE_ATTRIBUTE_READONLY: Windows refuses to remove a file that has it, and Git gives it to every object.
        if getattr(place.lstat(), "st_file_attributes", 0) & 0x1:
            place.chmod(0o600)
        function(path)
    except OSError as error:
        raise AstronousError(f"{path} could not be removed: {error}") from error
