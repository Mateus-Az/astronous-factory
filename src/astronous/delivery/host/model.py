"""What crosses the border between the factory and a code host, and the two ports at that border. Pure values.

Every text a person wrote on the host is untrusted data. Nothing here gives it a meaning for the factory.
"""

import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol

from astronous.common.errors import AstronousError

COMMIT = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
REQUEST_ID = re.compile(r"(?!.*\.\.)(?!.*\.lock$)[A-Za-z0-9]([A-Za-z0-9._-]{0,62}[A-Za-z0-9_-])?")

Cursor = Mapping[str, str]
"""How far a host was read. Only the host that wrote it understands it."""


class HostError(AstronousError):
    """The host refused one operation, or answered something that makes no sense."""


class HostUnavailableError(HostError):
    """Nothing can be asked of the host now. `retry_at` is when the host allows the next call, 0 when unknown."""

    def __init__(self, message: str, retry_at: float = 0.0) -> None:
        super().__init__(message)
        self.retry_at = retry_at


@dataclass(frozen=True)
class Issue:
    number: int
    title: str
    text: str
    author: str
    labels: tuple[str, ...]
    open: bool
    updated_at: str
    reason: str = ""
    """Why it was closed, in the words of the host."""


@dataclass(frozen=True)
class Comment:
    key: str
    number: int
    """The issue or pull request it belongs to."""
    text: str
    author: str
    by_person: bool
    updated_at: str
    edited: bool = False


@dataclass(frozen=True)
class Review:
    key: str
    number: int
    author: str
    approves: bool
    commit: str
    text: str
    at: str


class ProposalStatus(StrEnum):
    OPEN = "open"
    MERGED = "merged"
    CLOSED = "closed"


@dataclass(frozen=True)
class Proposal:
    """A pull request as the host shows it, or a delivered branch when the host has no pull requests."""

    branch: str
    status: ProposalStatus
    number: int = 0
    commit: str = ""
    merge_commit: str = ""
    url: str = ""


@dataclass(frozen=True)
class Changes:
    cursor: Cursor
    issues: tuple[Issue, ...] = ()
    comments: tuple[Comment, ...] = ()
    reviews: tuple[Review, ...] = ()
    proposals: tuple[Proposal, ...] = ()
    complete: bool = True
    """False when the host has more to read than one cycle takes."""


@dataclass(frozen=True)
class Link:
    """What joins one request to its objects on the host, and what was last sent to each."""

    request: str
    issue: int = 0
    followed: bool = False
    """The issue is open and carries the label."""
    content: str = ""
    """Digest of the title and text the factory knows."""
    proposal: int = 0
    branch: str = ""
    status: str = ""
    pushes: tuple[str, ...] = ()
    """Commits sent, or about to be sent, to the branch; the last one is the delivered commit."""
    comment: int = 0
    sent: Mapping[str, str] = field(default_factory=dict)
    failures: int = 0
    retry_at: float = 0.0

    @property
    def commit(self) -> str:
        return self.pushes[-1] if self.pushes else ""

    @property
    def pushed(self) -> bool:
        return "push" in self.sent

    @property
    def ended(self) -> bool:
        return self.status in (ProposalStatus.MERGED, ProposalStatus.CLOSED)


class EventKind(StrEnum):
    REQUESTED = "requested"
    EDITED = "edited"
    WITHDRAWN = "withdrawn"
    RESTORED = "restored"
    COMMENTED = "commented"
    APPROVED = "approved"
    REJECTED = "rejected"
    MERGED = "merged"
    ABANDONED = "abandoned"


@dataclass(frozen=True)
class Event:
    """Something that happened on the host. `title`, `text` and `author` are untrusted."""

    key: str
    kind: EventKind
    request: str
    at: str = ""
    title: str = ""
    text: str = ""
    author: str = ""
    person: str = ""
    """The factory's name for the author; empty when the configuration does not list that login."""
    commit: str = ""
    """Approved or rejected: the commit judged. Merged: the commit on the base branch."""
    reason: str = ""


class Result(StrEnum):
    PENDING = "pending"
    PASSED = "passed"
    FAILED = "failed"


@dataclass(frozen=True)
class Evidence:
    name: str
    result: Result
    detail: str = ""
    url: str = ""


@dataclass(frozen=True)
class Delivery:
    """What the host should show about one request. Publishing the same delivery again sends nothing."""

    request: str
    title: str
    result: Result = Result.PENDING
    note: str = ""
    commit: str = ""
    """Empty until there is work to show; then only the comment on the issue is written."""
    summary: str = ""
    evidence: tuple[Evidence, ...] = ()

    def __post_init__(self) -> None:
        if not REQUEST_ID.fullmatch(self.request):
            raise HostError(
                f"request id {self.request[:80]!r} cannot name a branch; use letters, digits, . _ -"
            )
        if self.commit and not COMMIT.fullmatch(self.commit):
            raise HostError(f"{self.request}: commit {self.commit[:80]!r} must be a full lowercase commit id")
        if not self.title.strip():
            raise HostError(f"{self.request}: a delivery needs a title")


def delivery_from(data: Mapping[str, Any]) -> Delivery:
    """Read a delivery written as JSON.

    Raises:
        HostError: A field is missing, unknown or has the wrong type.
    """
    try:
        evidence = tuple(
            Evidence(**{**item, "result": Result(item["result"])}) for item in data.get("evidence", ())
        )
        result = Result(data.get("result", Result.PENDING))
        delivery = Delivery(**{**data, "evidence": evidence, "result": result})
    except (TypeError, ValueError, KeyError, AttributeError) as error:
        raise HostError(f"not a valid delivery: {error}") from error
    texts = [delivery.title, delivery.note, delivery.summary]
    texts += [text for item in evidence for text in (item.name, item.detail, item.url)]
    if not all(isinstance(text, str) for text in texts):
        raise HostError(f"{delivery.request}: title, note, summary and evidence must be texts")
    return delivery


@dataclass(frozen=True)
class Draft:
    """The pull request the factory wants. Only `body` is kept up to date; a person may change the title."""

    request: str
    branch: str
    commit: str
    title: str
    body: str


@dataclass(frozen=True)
class Check:
    request: str
    commit: str
    result: Result
    note: str


@dataclass(frozen=True)
class Note:
    request: str
    number: int
    body: str


class CodeHost(Protocol):
    """Where issues live and work is delivered. Every write first looks for what an earlier try left behind."""

    def changes(self, cursor: Cursor, links: Sequence[Link]) -> Changes: ...

    def push(self, branch: str, commit: str, ours: Collection[str]) -> None:
        """Make the branch point to the commit. Refuse if it holds commits that are not `ours`."""

    def propose(self, draft: Draft, number: int) -> Proposal: ...

    def report(self, check: Check) -> None: ...

    def comment(self, note: Note, comment: int) -> int: ...


class Factory(Protocol):
    """The rest of the factory, as this module sees it."""

    def accept(self, event: Event) -> bool:
        """Store the event and return whether it is new. A repeated `key` must have no second effect."""

    def deliveries(self) -> Iterable[Delivery]: ...
