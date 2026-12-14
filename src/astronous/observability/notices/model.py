"""The values notices passes around. Plain data: nothing here reads a file, a clock or a process."""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Matter:
    """Something that waits for a person. `reason` is stable: the same reason is told once."""

    reason: str
    person: str
    project: str
    summary: str
    urgent: bool
    since: float


@dataclass(frozen=True)
class QuietHours:
    """A daily window in minutes after local midnight; it may cross midnight."""

    start: int
    end: int
    utc_offset_minutes: int


@dataclass(frozen=True)
class Person:
    name: str
    channels: tuple[str, ...]
    quiet: QuietHours | None
    escalate_to: str
    escalate_after_s: float


@dataclass(frozen=True)
class Rules:
    group_window_s: float
    max_items: int
    max_chars: int
    max_level: int
    max_deliveries: int
    retry_s: float
    retry_max_s: float
    forget_after_s: float
    default_person: str


@dataclass(frozen=True)
class Entry:
    """What was told about one reason. `sent_at` is 0 until a channel accepted the message."""

    reason: str
    owner: str
    person: str
    level: int
    first_seen: float
    last_seen: float
    sent_at: float
    attempts: int
    next_try: float
    gone_since: float


@dataclass(frozen=True)
class Ledger:
    entries: dict[str, Entry] = field(default_factory=dict)


@dataclass(frozen=True)
class Item:
    reason: str
    project: str
    summary: str
    since: float
    escalated_from: str


@dataclass(frozen=True)
class Delivery:
    person: str
    items: tuple[Item, ...]
    more: int
    urgent: bool


@dataclass(frozen=True)
class Message:
    person: str
    title: str
    body: str
    urgent: bool


@dataclass(frozen=True)
class Plan:
    deliveries: tuple[Delivery, ...]
    ledger: Ledger
    held: tuple[str, ...]
    unrouted: tuple[str, ...]
