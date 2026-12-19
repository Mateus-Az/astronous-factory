"""Results that wait for the coordinator, with their evidence, on disk until it has them.

A result stays 10 minutes after it was accepted: a coordinator that lost its last seconds in a power cut asks again.
"""

import hashlib
import json
import shutil
import threading
from collections.abc import Iterable, Mapping
from contextlib import suppress
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from astronous.common.clock import Clock
from astronous.common.files import read_json, write_json
from astronous.worker.client import Connection

KEPT_AFTER_ACCEPTED_S = 600.0
_MAX_GROUP_BYTES = 2 << 20


@dataclass(frozen=True)
class _Entry:
    result: Mapping[str, Any]
    missing: frozenset[str]
    """Evidence the coordinator does not have yet, by hash."""
    size: int
    accepted_at: float | None = None


class Spool:
    """One file per result, named by its token. Safe to use from several threads."""

    def __init__(self, root: Path, clock: Clock) -> None:
        self._results = root / "results"
        self._files = root / "evidence"
        self._boot_file = root / "boot.json"
        self._clock = clock
        self._lock = threading.Lock()
        self._files.mkdir(parents=True, exist_ok=True)
        loaded = [self._load(path) for path in sorted(self._results.glob("*.json"))]
        self._entries = {str(entry.result["token"]): entry for entry in loaded}
        self._left: set[str] = {path.name for path in self._files.iterdir()}
        """Evidence that may belong to no result any more; `purge` removes what nobody uses."""

    def put(self, result: Mapping[str, Any], files: Mapping[str, Path]) -> None:
        """Keep a result and move its evidence here. After this returns, a crash loses neither."""
        entry = _Entry(result, frozenset(files), len(json.dumps(result)))
        with self._lock:
            for sha256, path in files.items():
                self._store(sha256, path)
            self._save(str(result["token"]), entry)

    def has(self, token: str) -> bool:
        with self._lock:
            return token in self._entries

    def known(self) -> list[dict[str, str]]:
        """Return key and token of every result still here, accepted ones included."""
        with self._lock:
            results = [entry.result for entry in self._entries.values()]
        return [{"key": result["key"], "token": result["token"]} for result in results]

    def unanswered(self) -> list[dict[str, str]]:
        """Return key and token of every result the coordinator did not accept yet."""
        with self._lock:
            waiting = [entry.result for entry in self._entries.values() if entry.accepted_at is None]
        return [{"key": result["key"], "token": result["token"]} for result in waiting]

    def missing_evidence(self) -> tuple[str, ...]:
        with self._lock:
            waiting = (entry.missing for entry in self._entries.values() if entry.accepted_at is None)
            return tuple(sorted(frozenset[str]().union(*waiting)))

    def upload(self, connection: Connection, sha256: str) -> None:
        """Send one file; the results that only waited for it become ready."""
        connection.put_evidence(sha256, self._files / sha256)
        with self._lock:
            for token, entry in self._entries.items():
                if sha256 in entry.missing:
                    self._save(token, replace(entry, missing=entry.missing - {sha256}))

    def ready(self) -> list[Mapping[str, Any]]:
        """Return the next group of results whose evidence is stored, small enough for one request."""
        group: list[Mapping[str, Any]] = []
        size = 0
        with self._lock:
            for entry in self._entries.values():
                if entry.accepted_at is not None or entry.missing:
                    continue
                size += entry.size
                if group and size > _MAX_GROUP_BYTES:
                    break
                group.append(entry.result)
        return group

    def accept(self, keys: Iterable[str]) -> None:
        now, accepted = self._clock(), frozenset(keys)
        with self._lock:
            for token, entry in self._entries.items():
                if entry.result["key"] in accepted and entry.accepted_at is None:
                    self._save(token, replace(entry, accepted_at=now))

    def drop(self, keys: Iterable[str]) -> None:
        """Forget results the coordinator will never take: their jobs belong to somebody else now."""
        refused = frozenset(keys)
        with self._lock:
            tokens = {token for token, entry in self._entries.items() if entry.result["key"] in refused}
        self._remove(tokens)

    def drop_token(self, token: str) -> None:
        """Forget one result by its token, the only name left when the coordinator has no such job."""
        self._remove({token})

    def meet(self, coordinator_boot: str) -> None:
        """Offer accepted results again when the coordinator is not the one that accepted them."""
        if read_json(self._boot_file) == coordinator_boot:
            return
        with self._lock:
            for token, entry in self._entries.items():
                # It may have lost the evidence together with the row; storing it twice is harmless.
                hashes = frozenset(item["sha256"] for item in entry.result["evidence"])
                self._save(token, replace(entry, accepted_at=None, missing=hashes))
        write_json(self._boot_file, coordinator_boot)

    def purge(self) -> None:
        """Remove what was accepted long enough ago."""
        limit = self._clock() - KEPT_AFTER_ACCEPTED_S
        with self._lock:
            old = {
                token
                for token, entry in self._entries.items()
                if entry.accepted_at is not None and entry.accepted_at <= limit
            }
        self._remove(old)

    def _remove(self, tokens: set[str]) -> None:
        with self._lock:
            gone = [self._entries.pop(token) for token in tokens if token in self._entries]
            used = {item["sha256"] for entry in self._entries.values() for item in entry.result["evidence"]}
            for token in tokens:
                self._path(token).unlink(missing_ok=True)
            self._left |= {item["sha256"] for entry in gone for item in entry.result["evidence"]}
            for sha256 in self._left - used:
                # Windows does not delete a file that is being sent; the next `purge` tries again.
                with suppress(PermissionError):
                    (self._files / sha256).unlink(missing_ok=True)
                    self._left.discard(sha256)
            self._left -= used

    def _save(self, token: str, entry: _Entry) -> None:
        self._entries[token] = entry
        record = {
            "result": entry.result,
            "missing": sorted(entry.missing),
            "accepted": entry.accepted_at is not None,
        }
        write_json(self._path(token), record)

    def _store(self, sha256: str, path: Path) -> None:
        stored = self._files / sha256
        if not stored.exists():
            temporary = stored.with_suffix(".new")
            shutil.copyfile(path, temporary)
            temporary.replace(stored)

    def _path(self, token: str) -> Path:
        # A token is text from the network; its hash is always a safe file name.
        return self._results / f"{hashlib.sha256(token.encode()).hexdigest()[:32]}.json"

    def _load(self, path: Path) -> _Entry:
        stored = read_json(path)
        # The old time of acceptance means nothing to this clock, so the wait starts again.
        accepted_at = self._clock() if stored["accepted"] else None
        result = stored["result"]
        return _Entry(result, frozenset(stored["missing"]), len(json.dumps(result)), accepted_at)
