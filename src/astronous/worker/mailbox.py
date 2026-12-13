"""Puts messages where a running agent reads them, and says which ones it read."""

import hashlib
import threading
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from astronous.common.clock import Clock
from astronous.common.files import write_text
from astronous.knowledge.messaging import Draft, MessageStore, Messenger, load_settings

READER = "agent"
"""Each job has its own message folder, so the reader always has the same name."""
PLAIN = "plain"
"""A job that has this folder below its messages has an agent that reads them as files, and sends no receipt."""
_SENDER = "coordinator"
_KEPT_MINUTES = 24 * 60.0
"""The coordinator decides when a message is late; here it only has to outlive a long step of the agent."""


def open_plain(folder: Path) -> Path:
    """Make the folder of messages as files below `folder`, with those that came before it, and return it.

    `deliver` stores a message before it looks for this folder, so one of the two always writes the file.
    """
    plain = folder / PLAIN
    # An earlier agent could write here, and a link or a forged name would send a file somewhere else.
    if plain.is_symlink():
        plain.unlink()
    plain.mkdir(exist_ok=True)
    for message in MessageStore(folder).inbox(READER):
        if message.generation.isdecimal():
            write_text(plain / f"{message.generation}.txt", message.text)
    return plain.resolve()


@dataclass(frozen=True)
class _Delivery:
    store: MessageStore
    local_id: str


class Mailbox:
    """Delivers each message once, however often the coordinator repeats it."""

    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        self._settings = load_settings()
        self._waiting: dict[int, _Delivery] = {}
        self._read: set[int] = set()
        self._lock = threading.Lock()

    def deliver(self, message: Mapping[str, Any], folder: Path) -> None:
        """Hand over one message of `sync` to the job whose messages live in `folder`."""
        identifier = int(message["id"])
        with self._lock:
            if identifier in self._waiting or identifier in self._read:
                return
        store = MessageStore(folder)
        # The subject and generation make a repeated message, also after a restart, the same local message.
        draft = Draft(
            recipient=READER,
            sender=_SENDER,
            text=self._fitting(str(message["text"]), folder),
            subject=f"message-{identifier}",
            generation=str(identifier),
            ttl_minutes=_KEPT_MINUTES,
        )
        sent = Messenger(store, self._settings, self._clock).send(draft)
        plain = folder / PLAIN
        if plain.is_dir() and not plain.is_symlink():
            write_text(plain / f"{identifier}.txt", str(message["text"]))
        with self._lock:
            self._waiting[identifier] = _Delivery(store, sent.message.id)

    def _fitting(self, text: str, folder: Path) -> str:
        if len(text.encode()) <= self._settings.max_text_bytes:
            return text
        path = folder / f"{hashlib.sha256(text.encode()).hexdigest()[:16]}.txt"
        write_text(path, text)
        return f"This message is long. Read it all in {path}"

    def receipts(self) -> list[int]:
        """Return the messages read and not yet reported. The cost follows the messages that are unread."""
        with self._lock:
            waiting = dict(self._waiting)
        for identifier, delivery in waiting.items():
            if delivery.store.receipt(delivery.local_id, READER).delivered_at is not None:
                with self._lock:
                    self._waiting.pop(identifier, None)
                    self._read.add(identifier)
        with self._lock:
            return sorted(self._read)

    def reported(self, identifiers: Iterable[int]) -> None:
        """Forget receipts the coordinator has."""
        with self._lock:
            self._read.difference_update(identifiers)
