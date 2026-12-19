"""Files that hold messages, receipts, cancel marks and the event trail. Stores facts; decides nothing.

Layout under the root, one JSON file per fact so concurrent writers never share a file:
    inbox/<recipient>/<id>.json      the message, never rewritten
    receipts/<id>/<recipient>.json   delivery and confirmation by one recipient
    cancelled/<id>.json              why a message was withdrawn
    quarantine/                      files that could not be read, kept for inspection
    trail.jsonl                      one line per event
"""

import json
import logging
import zlib
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any, TypeVar

from astronous.common.files import append_line, exclusive_lock, once_free, write_json
from astronous.common.names import file_name, name_of
from astronous.knowledge.messaging.model import Message, Receipt

LOG = logging.getLogger(__name__)
T = TypeVar("T")
_LOCK_STRIPES = 64


def _receipt_from(raw: Mapping[str, Any]) -> Receipt:
    return Receipt(**raw)


class MessageStore:
    def __init__(self, root: Path) -> None:
        self._root = root

    def save(self, message: Message) -> None:
        write_json(self._message_path(message.id, message.recipient), message.to_dict())

    def holds(self, message: Message) -> bool:
        return self._message_path(message.id, message.recipient).exists()

    def inbox(self, recipient: str) -> list[Message]:
        """Return the messages of one inbox, oldest first. A missing inbox is an empty one."""
        folder = self._root / "inbox" / file_name(recipient)
        loaded = (self._load(path, Message.from_dict) for path in sorted(folder.glob("*.json")))
        return [message for message in loaded if message is not None]

    def recipients(self) -> list[str]:
        return sorted(name_of(path.name) for path in (self._root / "inbox").glob("*") if path.is_dir())

    def find(self, message_id: str, recipients: list[str]) -> Message | None:
        for recipient in recipients:
            message = self._load(self._message_path(message_id, recipient), Message.from_dict)
            if message is not None:
                return message
        return None

    def receipt(self, message_id: str, recipient: str) -> Receipt:
        found = self._load(self._receipt_path(message_id, recipient), _receipt_from)
        return found or Receipt()

    def receipts_of(self, message_id: str) -> dict[str, Receipt]:
        folder = self._root / "receipts" / file_name(message_id)
        pairs = ((name_of(path.stem), self._load(path, _receipt_from)) for path in folder.glob("*.json"))
        return {name: receipt for name, receipt in pairs if receipt is not None}

    def save_receipt(self, message_id: str, recipient: str, receipt: Receipt) -> None:
        write_json(self._receipt_path(message_id, recipient), receipt.__dict__)

    def locked(self, recipient: str) -> AbstractContextManager[None]:
        """Serialize read-then-write of one recipient's receipts; other recipients are not blocked."""
        return exclusive_lock(self._root / "locks" / f"{file_name(recipient)}.lock")

    def message_locked(self, message_id: str) -> AbstractContextManager[None]:
        """Serialize cancel, confirm and delivery of one message, so a cancelled message is never delivered or confirmed.

        LIMIT: messages share a fixed set of locks by hash of their id; give each its own when contention shows.
        """
        stripe = zlib.crc32(message_id.encode()) % _LOCK_STRIPES
        return exclusive_lock(self._root / "locks" / "messages" / f"{stripe}.lock")

    def inbox_locked(self, recipient: str) -> AbstractContextManager[None]:
        """Serialize the check-then-write of senders to one inbox, apart from the readers' lock."""
        return exclusive_lock(self._root / "locks" / "inbox" / f"{file_name(recipient)}.lock")

    def cancelled_ids(self) -> set[str]:
        return {name_of(path.stem) for path in (self._root / "cancelled").glob("*.json")}

    def mark_cancelled(self, message_id: str, reason: str, at: float) -> None:
        write_json(self._root / "cancelled" / f"{file_name(message_id)}.json", {"reason": reason, "at": at})

    def record(self, event: str, message_id: str, recipient: str, at: float) -> None:
        """Append to the trail. The trail is evidence, not state: a failure here must not stop a message."""
        line = json.dumps({"ts": at, "id": message_id, "event": event, "recipient": recipient})
        try:
            append_line(self._root / "trail.jsonl", line)
        except OSError as error:
            LOG.warning("trail not written (%s); the %s of %s still happened", error, event, message_id)

    def _message_path(self, message_id: str, recipient: str) -> Path:
        return self._root / "inbox" / file_name(recipient) / f"{file_name(message_id)}.json"

    def _receipt_path(self, message_id: str, recipient: str) -> Path:
        return self._root / "receipts" / file_name(message_id) / f"{file_name(recipient)}.json"

    def _load(self, path: Path, build: Callable[[Any], T]) -> T | None:
        """Return the built value, None when the file is gone, and quarantine a file that cannot be read."""
        try:
            return build(json.loads(once_free(lambda: path.read_text(encoding="utf-8"), "read", path)))
        except FileNotFoundError:
            return None
        except (ValueError, TypeError):
            self._quarantine(path)
            return None

    def _quarantine(self, path: Path) -> None:
        target = self._root / "quarantine" / f"{path.parent.name}__{path.name}"
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            once_free(lambda: path.replace(target), "move", path)
        except FileNotFoundError:
            return  # another reader quarantined it first
        LOG.warning("%s is corrupt; moved to %s", path.name, target)
