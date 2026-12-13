"""Sending, delivering, confirming and cancelling messages. Decisions only; files are the store's job.

Time and randomness are passed in, so the same facts always give the same result.
"""

import json
import math
import secrets
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any

from astronous.common.clock import Clock
from astronous.knowledge.messaging.model import (
    Message,
    MessageError,
    Receipt,
    State,
    state_of,
    validate_name,
)
from astronous.knowledge.messaging.settings import PriorityRule, Settings
from astronous.knowledge.messaging.store import MessageStore

SYSTEM_SENDER = "messaging"


@dataclass(frozen=True)
class Draft:
    """What a sender asks for. Empty optional fields take the configured defaults."""

    recipient: str
    sender: str
    text: str
    owner: str = ""
    subject: str = ""
    priority: str = ""
    kind: str = ""
    data: Mapping[str, Any] = field(default_factory=dict)
    ttl_minutes: float | None = None
    deliver_after: float | None = None
    requires_confirmation: bool = False
    replaces_same_subject: bool = False
    generation: str = ""


@dataclass(frozen=True)
class SendResult:
    message: Message
    repeated: bool


@dataclass(frozen=True)
class Inbox:
    recipient: str
    at: float
    messages: tuple[Message, ...]
    awaiting_confirmation: tuple[str, ...]


@dataclass(frozen=True)
class PendingQuery:
    recipient: str | None = None
    owner: str | None = None
    overdue_only: bool = False
    audience: tuple[str, ...] = ()
    """Readers of broadcast messages known to the caller, beyond those that already read one."""


@dataclass(frozen=True)
class PendingItem:
    message: Message
    recipient: str
    state: State


def _random_token() -> str:
    return secrets.token_hex(2)


class Messenger:
    def __init__(
        self,
        store: MessageStore,
        settings: Settings,
        clock: Clock,
        token: Callable[[], str] = _random_token,
    ) -> None:
        self._store = store
        self._settings = settings
        self._clock = clock
        self._token = token

    def send(self, draft: Draft) -> SendResult:
        """Queue a message.

        A repeated generation for the same recipient and subject returns the first message instead of
        creating another, so a check that fires every cycle never floods an inbox.

        Raises:
            MessageError: A field is invalid, a limit is exceeded or the inbox is full.
        """
        now = self._clock()
        message = self._build(draft, now)
        with self._store.inbox_locked(message.recipient):
            message = self._unused_id(message)
            live = self._live(message.recipient)
            repeated = self._same_generation(message, live)
            if repeated:
                return SendResult(repeated, True)
            if draft.replaces_same_subject and message.subject:
                live = self._withdraw_unreceived(live, message.subject, "replaced", now)
            self._make_room(message, live, now)
            self._store.save(message)
        self._store.record("created", message.id, message.recipient, now)
        return SendResult(message, False)

    def read(self, recipient: str) -> Inbox:
        """Deliver each new message once and list the ones still waiting for a confirmation.

        Raises:
            MessageError: `recipient` is not a valid reader name.
        """
        now = self._clock()
        delivered: list[Message] = []
        awaiting: list[str] = []
        for message in self._addressed_to(self._reader(recipient)):
            state = self._state(message, recipient, now)
            if (
                state is State.PENDING
                and message.deliver_after <= now
                and self._deliver(message, recipient, now)
            ):
                delivered.append(message)
                state = State.DELIVERED
            if message.requires_confirmation and state is State.DELIVERED:
                awaiting.append(message.id)
        return Inbox(recipient, now, tuple(delivered), tuple(awaiting))

    def confirm(self, message_id: str, recipient: str, note: str = "") -> Receipt:
        """Record that `recipient` acted on a message. Confirming twice keeps the first confirmation.

        Raises:
            MessageError: The message does not exist for this recipient, or it was cancelled.
        """
        now = self._clock()
        message = self._store.find(validate_name(message_id, "message id"), self._inboxes_of(recipient))
        if message is None:
            raise MessageError(
                f"message {message_id} does not exist for {recipient}; check the id with `pending`"
            )
        with self._store.message_locked(message_id), self._store.locked(recipient):
            if message_id in self._store.cancelled_ids():
                raise MessageError(f"message {message_id} was cancelled; there is nothing to confirm")
            current = self._store.receipt(message_id, recipient)
            if current.confirmed_at is not None:
                return current
            receipt = Receipt(current.delivered_at or now, now, note[: self._settings.max_note_chars])
            self._store.save_receipt(message_id, recipient, receipt)
        self._store.record("confirmed", message_id, recipient, now)
        return receipt

    def cancel(self, message_id: str, reason: str = "") -> None:
        """Withdraw a message nobody confirmed yet. Cancelling twice is harmless.

        Raises:
            MessageError: The message does not exist or a recipient already confirmed it.
        """
        now = self._clock()
        message = self._store.find(validate_name(message_id, "message id"), self._store.recipients())
        if message is None:
            raise MessageError(f"message {message_id} does not exist; check the id with `pending`")
        with self._store.message_locked(message_id):
            confirmed = (receipt.confirmed_at for receipt in self._store.receipts_of(message_id).values())
            if any(moment is not None for moment in confirmed):
                raise MessageError(f"message {message_id} was already confirmed and cannot be withdrawn")
            self._cancel(message, reason[: self._settings.max_note_chars], now)

    def pending(self, query: PendingQuery) -> list[PendingItem]:
        """List what still needs an action, without delivering or changing anything.

        Raises:
            MessageError: A name in `recipient` or `audience` is not a valid reader name.
        """
        now = self._clock()
        for name in (query.recipient, *query.audience):
            if name:
                self._reader(name)
        items = []
        for message in self._messages_for(query):
            for recipient in self._targets(message, query):
                state = self._state(message, recipient, now)
                if self._is_open(message, state) and self._matches(message, query, now):
                    items.append(PendingItem(message, recipient, state))
        return items

    def blocking(self, recipient: str) -> list[str]:
        """Return ids of messages that demand confirmation, are due and still within their deadline."""
        now = self._clock()
        due = (
            message
            for message in self._addressed_to(self._reader(recipient))
            if message.requires_confirmation and message.deliver_after <= now
        )
        open_states = (State.PENDING, State.DELIVERED)
        return [message.id for message in due if self._state(message, recipient, now) in open_states]

    def escalate(self, audience: Sequence[str] = ()) -> list[Message]:
        """Tell the escalation recipient, once per reader, about a demanded confirmation that never came."""
        now = self._clock()
        created = []
        for item in self.pending(PendingQuery(overdue_only=True, audience=tuple(audience))):
            if item.message.requires_confirmation:
                result = self.send(self._escalation(item, now))
                if not result.repeated:
                    created.append(result.message)
        return created

    def _escalation(self, item: PendingItem, now: float) -> Draft:
        late = max(0, int((now - item.message.deadline) // 60))
        text = (
            f"{item.recipient} did not confirm {item.message.id} from {item.message.sender} "
            f"(owner {item.message.owner}); {late} minute(s) past its deadline"
        )
        return Draft(
            recipient=self._settings.escalation_recipient,
            sender=SYSTEM_SENDER,
            text=text,
            subject=f"unread:{item.message.id}",
            generation=item.recipient,
        )

    def _build(self, draft: Draft, now: float) -> Message:
        settings = self._settings
        sender = validate_name(draft.sender, "sender")
        priority = draft.priority or settings.default_priority
        kind = draft.kind or settings.default_kind
        if priority not in settings.priorities:
            raise MessageError(f"unknown priority {priority!r}; configured: {list(settings.priorities)}")
        if kind not in settings.kinds:
            raise MessageError(f"unknown kind {kind!r}; configured: {list(settings.kinds)}")
        ttl = self._ttl_minutes(draft, settings.priorities[priority])
        return Message(
            id=self._new_id(now),
            recipient=validate_name(draft.recipient, "recipient"),
            sender=sender,
            owner=validate_name(draft.owner or sender, "owner"),
            subject=self._checked_label(draft.subject, "subject"),
            text=self._checked_text(draft.text),
            priority=priority,
            kind=kind,
            requires_confirmation=draft.requires_confirmation
            or settings.priorities[priority].requires_confirmation,
            created_at=now,
            deliver_after=self._delivery_time(draft, now),
            deadline=now + 60 * ttl,
            generation=self._checked_label(draft.generation, "generation"),
            data=self._checked_data(draft.data),
        )

    @staticmethod
    def _ttl_minutes(draft: Draft, rule: PriorityRule) -> float:
        ttl = rule.ttl_minutes if draft.ttl_minutes is None else draft.ttl_minutes
        if not math.isfinite(ttl) or ttl <= 0:
            raise MessageError(f"ttl_minutes must be a positive number, got {ttl}")
        return ttl

    @staticmethod
    def _delivery_time(draft: Draft, now: float) -> float:
        if draft.deliver_after is None:
            return now
        if not math.isfinite(draft.deliver_after):
            raise MessageError(f"deliver_after must be a moment in time, got {draft.deliver_after}")
        return draft.deliver_after

    def _checked_label(self, value: str, role: str) -> str:
        if len(value) > self._settings.max_subject_chars:
            raise MessageError(
                f"{role} has {len(value)} characters, the limit is {self._settings.max_subject_chars}"
            )
        return value

    def _checked_text(self, text: str) -> str:
        text = text.strip()
        size = len(text.encode())
        if not text:
            raise MessageError("the message text is empty")
        if size > self._settings.max_text_bytes:
            raise MessageError(
                f"text has {size} bytes, the limit is {self._settings.max_text_bytes}; "
                "write the detail to a file and cite its path"
            )
        return text

    def _checked_data(self, data: Mapping[str, Any]) -> Mapping[str, Any]:
        if not isinstance(data, Mapping):
            raise MessageError("data must be a JSON object")
        try:
            size = len(json.dumps(data).encode())
        except (TypeError, ValueError, RecursionError) as error:
            raise MessageError(f"data is not plain JSON, or is nested too deep: {error}") from error
        if size > self._settings.max_data_bytes:
            raise MessageError(f"data has {size} bytes, the limit is {self._settings.max_data_bytes}")
        return dict(data)

    def _new_id(self, now: float) -> str:
        """Time first so ids sort by creation; microseconds and a token keep simultaneous senders apart."""
        stamp = datetime.fromtimestamp(now, UTC).strftime("%Y%m%dT%H%M%S%f")
        return f"{stamp}-{self._token()}"

    def _unused_id(self, message: Message) -> Message:
        """A message never takes the file of another: a clash adds a counter to the id."""
        base, number = message.id, 1
        while self._store.holds(message):
            number += 1
            message = replace(message, id=f"{base}-{number}")
        return message

    def _live(self, recipient: str) -> list[Message]:
        cancelled = self._store.cancelled_ids()
        return [message for message in self._store.inbox(recipient) if message.id not in cancelled]

    @staticmethod
    def _same_generation(message: Message, live: list[Message]) -> Message | None:
        if not message.generation:
            return None
        key = (message.subject, message.generation)
        return next((other for other in live if (other.subject, other.generation) == key), None)

    def _withdraw_unreceived(
        self, live: list[Message], subject: str, reason: str, now: float
    ) -> list[Message]:
        replaced = [m for m in live if m.subject == subject and self._cancel_unreceived(m, reason, now)]
        return [message for message in live if message not in replaced]

    def _make_room(self, new: Message, live: list[Message], now: float) -> None:
        """Refuse a flood, but let a higher priority take the slot of the oldest unread lower one."""
        open_messages = [message for message in live if message.deadline > now]
        if len(open_messages) < self._settings.max_open_per_inbox:
            return
        rank = self._settings.rank
        yielding = [
            message
            for message in open_messages
            if rank(message.priority) < rank(new.priority) and not self._store.receipts_of(message.id)
        ]
        if not any(self._cancel_unreceived(message, "gave-way", now) for message in yielding):
            raise MessageError(
                f"inbox {new.recipient} is full ({len(open_messages)} open messages); "
                "wait for confirmations or cancel some"
            )

    def _cancel_unreceived(self, message: Message, reason: str, now: float) -> bool:
        """Cancel a message that no reader has received, looking again under its lock; say whether it was."""
        with self._store.message_locked(message.id):
            if self._store.receipts_of(message.id):
                return False
            self._cancel(message, reason, now)
            return True

    def _cancel(self, message: Message, reason: str, now: float) -> None:
        self._store.mark_cancelled(message.id, reason, now)
        self._store.record("cancelled", message.id, message.recipient, now)

    def _reader(self, name: str) -> str:
        if name == self._settings.broadcast:
            raise MessageError(f"{name!r} is the broadcast name, not a reader; read as a named agent")
        return validate_name(name, "reader")

    def _inboxes_of(self, recipient: str) -> list[str]:
        return [self._reader(recipient), self._settings.broadcast]

    def _addressed_to(self, recipient: str) -> list[Message]:
        cancelled = self._store.cancelled_ids()
        messages = [m for inbox in self._inboxes_of(recipient) for m in self._store.inbox(inbox)]
        return sorted((m for m in messages if m.id not in cancelled), key=lambda m: m.id)

    def _state(self, message: Message, recipient: str, now: float) -> State:
        return state_of(message, self._store.receipt(message.id, recipient), now)

    def _deliver(self, message: Message, recipient: str, now: float) -> bool:
        """Mark delivery under a lock, so of two simultaneous readers exactly one receives the message."""
        with self._store.message_locked(message.id), self._store.locked(recipient):
            if message.id in self._store.cancelled_ids():
                return False
            if self._store.receipt(message.id, recipient).delivered_at is not None:
                return False
            self._store.save_receipt(message.id, recipient, Receipt(delivered_at=now))
        self._store.record("delivered", message.id, recipient, now)
        return True

    def _messages_for(self, query: PendingQuery) -> list[Message]:
        cancelled = self._store.cancelled_ids()
        inboxes = self._inboxes_of(query.recipient) if query.recipient else self._store.recipients()
        messages = [m for inbox in inboxes for m in self._store.inbox(inbox) if m.id not in cancelled]
        return sorted(messages, key=lambda m: m.id)

    def _targets(self, message: Message, query: PendingQuery) -> list[str]:
        if query.recipient:
            return [query.recipient]
        if message.recipient != self._settings.broadcast:
            return [message.recipient]
        known = set(self._store.receipts_of(message.id)) | set(query.audience)
        return sorted(known) or [message.recipient]

    @staticmethod
    def _is_open(message: Message, state: State) -> bool:
        if state is State.DELIVERED:
            return message.requires_confirmation
        return state in (State.PENDING, State.EXPIRED)

    def _matches(self, message: Message, query: PendingQuery, now: float) -> bool:
        if query.owner and message.owner != query.owner:
            return False
        return not query.overdue_only or now > message.deadline
