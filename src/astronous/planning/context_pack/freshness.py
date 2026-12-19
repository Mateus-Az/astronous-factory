"""Decides whether a pack is still current by comparing two snapshots of the facts it depended on. Pure."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

BASE_MOVED = "base_moved"
MESSAGE_NEW = "message_new"
MESSAGE_GONE = "message_gone"
LESSON_NEW = "lesson_new"
NEIGHBOR_FILE = "neighbor_file"
RULES_CHANGED = "rules_changed"


@dataclass(frozen=True)
class Snapshot:
    base_sha: str
    message_ids: tuple[str, ...]
    lesson_ids: tuple[str, ...]
    shared_files: tuple[str, ...]
    rules: tuple[tuple[str, str], ...]

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> "Snapshot":
        return cls(
            str(raw["base_sha"]),
            tuple(raw["message_ids"]),
            tuple(raw["lesson_ids"]),
            tuple(raw["shared_files"]),
            tuple((path, digest) for path, digest in raw["rules"]),
        )

    def to_mapping(self) -> dict[str, Any]:
        return {
            "base_sha": self.base_sha,
            "message_ids": list(self.message_ids),
            "lesson_ids": list(self.lesson_ids),
            "shared_files": list(self.shared_files),
            "rules": [list(pair) for pair in self.rules],
        }


@dataclass(frozen=True)
class Change:
    kind: str
    key: str

    def describe(self) -> str:
        return _WORDS[self.kind].format(key=self.key)


_WORDS = {
    BASE_MOVED: "base moved to {key}",
    MESSAGE_NEW: "new message {key}",
    MESSAGE_GONE: "message {key} is gone (expired, cancelled or acknowledged)",
    LESSON_NEW: "new lesson {key}",
    NEIGHBOR_FILE: "neighbor touched {key}",
    RULES_CHANGED: "shared rules changed: {key}",
}


def differences(before: Snapshot, after: Snapshot) -> tuple[Change, ...]:
    """What is new or gone in `after` compared with `before`, in a fixed order."""
    changes = []
    if before.base_sha != after.base_sha:
        changes.append(Change(BASE_MOVED, after.base_sha[:10] or "unknown"))
    changes += _added(MESSAGE_NEW, before.message_ids, after.message_ids)
    changes += _added(MESSAGE_GONE, after.message_ids, before.message_ids)
    changes += _added(LESSON_NEW, before.lesson_ids, after.lesson_ids)
    changes += _added(NEIGHBOR_FILE, before.shared_files, after.shared_files)
    known, current = dict(before.rules), dict(after.rules)
    paths = dict.fromkeys(path for path, _ in (*after.rules, *before.rules))
    changes += [Change(RULES_CHANGED, path) for path in paths if known.get(path) != current.get(path)]
    return tuple(changes)


def _added(kind: str, before: Iterable[str], after: Iterable[str]) -> list[Change]:
    seen = set(before)
    return [Change(kind, key) for key in after if key not in seen]
