"""Keeps one JSON file per request. Replaces a record only if nobody changed it since it was read."""

import re
from collections.abc import Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path

from astronous.common.errors import StateError
from astronous.common.files import exclusive_lock, once_free, read_json, write_json
from astronous.common.names import file_name, name_of
from astronous.engine.state.model import Request, from_record, to_record

_SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


@dataclass(frozen=True)
class Problem:
    """A request that could not be read or updated; the others go on."""

    id: str
    error: str


class RequestStore:
    """Open requests live in `open/`, ended ones in `closed/`, so a cycle never pays for the past."""

    def __init__(self, root: Path) -> None:
        self._root = root
        self._cache: dict[Path, tuple[tuple[int, int, int], Request]] = {}

    def load(self, request_id: str) -> Request:
        """Return one request, open or closed.

        Raises:
            StateError: It does not exist, or its file is corrupt.
        """
        request = self.find(request_id)
        if not request:
            raise StateError(f"request {request_id} does not exist")
        return request

    def find(self, request_id: str) -> Request | None:
        # Closing renames from one directory to the other, so the first one is checked again at the end.
        for directory in ("open", "closed", "open"):
            try:
                return self._read(self._path(directory, request_id))
            except FileNotFoundError:
                continue
        return None

    def load_open(self) -> tuple[dict[str, Request], list[Problem]]:
        """Return every open request, and the ones whose file is corrupt. Unchanged files are not parsed again."""
        requests: dict[str, Request] = {}
        problems: list[Problem] = []
        directory = self._root / "open"
        paths = sorted(directory.glob("[!.]*.json"))
        # Another process may have closed requests; what nobody opens again must not stay in memory.
        for gone in {path for path in self._cache if path.parent == directory} - set(paths):
            del self._cache[gone]
        for path in paths:
            try:
                requests[name_of(path.stem)] = self._read(path)
            except FileNotFoundError:
                continue
            except StateError as error:
                problems.append(Problem(name_of(path.stem), str(error)))
        return requests, problems

    def create(self, request: Request) -> None:
        """Store a new request.

        Raises:
            StateError: The id is taken or unsafe as a file name, or the request would end up waiting for itself.
        """
        path = self._path("open", request.id)
        with self._lock():
            if path.exists() or self._path("closed", request.id).exists():
                raise StateError(f"request {request.id} already exists")
            self._require_no_cycle(request)
            write_json(path, to_record(request))

    def replace(self, seen: Request, request: Request, *, closed: bool) -> bool:
        """Store `request` if the record is still `seen`; return False when somebody else changed it first."""
        path = self._path("open", request.id)
        with self._lock():
            # Not the cache: two writes within one clock tick can leave the same file signature.
            if not path.exists() or self._parse(path) != seen:
                return False
            write_json(path, to_record(request))
            if closed:
                target = self._path("closed", request.id)
                target.parent.mkdir(parents=True, exist_ok=True)
                once_free(lambda: path.replace(target), "move", path)
                self._cache.pop(path, None)
        return True

    def _require_no_cycle(self, request: Request) -> None:
        pending, visited = list(request.depends_on), set()
        while pending:
            current = pending.pop()
            if current == request.id:
                raise StateError(f"circular dependency: {request.id} would wait for itself")
            if current not in visited:
                visited.add(current)
                dependency = self.find(current)
                pending.extend(dependency.depends_on if dependency else ())

    def _read(self, path: Path) -> Request:
        status = path.stat()
        signature = (status.st_mtime_ns, status.st_size, status.st_ino)
        cached = self._cache.get(path)
        if cached and cached[0] == signature:
            return cached[1]
        request = self._parse(path)
        self._cache[path] = (signature, request)
        return request

    def _parse(self, path: Path) -> Request:
        absent = object()
        record = read_json(path, absent)
        if record is absent:
            raise FileNotFoundError(path)
        if not isinstance(record, Mapping) or record.get("id") != name_of(path.stem):
            raise StateError(f"{path} does not hold request {name_of(path.stem)}; restore it from a backup")
        return from_record(record)

    def _path(self, directory: str, request_id: str) -> Path:
        if not _SAFE_ID.fullmatch(request_id):
            raise StateError(f"invalid id {request_id!r}: use letters, digits, dot, underscore and hyphen")
        return self._root / directory / f"{file_name(request_id)}.json"

    def _lock(self) -> AbstractContextManager[None]:
        return exclusive_lock(self._root / "requests.lock")
