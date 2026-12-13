"""Message values and the rule that derives a message state. Pure: no files, no clock, no randomness."""

import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Any

from astronous.common.errors import AstronousError

NAME_PATTERN = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,199}")
"""Long enough for the id of any request, and short enough for a file name with its suffix."""


class MessageError(AstronousError):
    """A message, name or limit is not acceptable. The text says what to change."""


def validate_name(value: str, role: str) -> str:
    """Accept only names that are safe as a file name, so a recipient can never escape its folder."""
    if not NAME_PATTERN.fullmatch(value):
        raise MessageError(
            f"invalid {role} {value!r}: use up to 200 letters, digits, dot, dash or underscore, "
            "not starting with a dot or a dash"
        )
    return value


class State(StrEnum):
    PENDING = "pending"
    DELIVERED = "delivered"
    CONFIRMED = "confirmed"
    EXPIRED = "expired"


@dataclass(frozen=True)
class Message:
    """Immutable once written; everything that changes later lives in receipts and cancel marks."""

    id: str
    recipient: str
    sender: str
    owner: str
    subject: str
    text: str
    priority: str
    kind: str
    requires_confirmation: bool
    created_at: float
    deliver_after: float
    deadline: float
    generation: str = ""
    data: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "Message":
        """Build a message from stored JSON.

        Raises:
            ValueError: A field is missing or unexpected, so the file is corrupt.
        """
        try:
            return cls(**raw)
        except TypeError as error:
            raise ValueError(f"not a message: {error}") from error


@dataclass(frozen=True)
class Receipt:
    """What one recipient did with one message."""

    delivered_at: float | None = None
    confirmed_at: float | None = None
    note: str = ""


def state_of(message: Message, receipt: Receipt, now: float) -> State:
    """Return the state of a message for one recipient.

    A delivered message that needs confirmation and passed its deadline is `expired`: the order was
    seen but never acknowledged, which the owner must be able to tell from a message nobody saw.
    """
    if receipt.confirmed_at is not None:
        return State.CONFIRMED
    overdue = now > message.deadline
    if receipt.delivered_at is not None:
        return State.EXPIRED if overdue and message.requires_confirmation else State.DELIVERED
    return State.EXPIRED if overdue else State.PENDING
