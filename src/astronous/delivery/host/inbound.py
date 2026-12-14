"""Turns what changed on the host into events for the factory. Pure: same changes and links, same events.

An issue is never an order. The only words with a meaning are `/approve COMMIT` and `/reject COMMIT` at the start of a
comment, and only from a login that the configuration maps to a person.
"""

import hashlib
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace

from astronous.delivery.host.model import (
    Changes,
    Comment,
    Event,
    EventKind,
    Issue,
    Link,
    Proposal,
    ProposalStatus,
    Review,
)
from astronous.delivery.host.render import clean
from astronous.delivery.host.settings import Settings

MAX_TEXT = 65_536
_MARKER = "<!-- astronous:"
_DECISION = re.compile(r"/(approve|reject)\b[ \t]*([0-9a-f]{7,64})?(?![0-9A-Za-z])[ \t]*(.*)", re.DOTALL)

Links = Mapping[str, Link]


@dataclass(frozen=True)
class Interpretation:
    events: tuple[Event, ...]
    links: dict[str, Link]


def interpret(changes: Changes, links: Links, settings: Settings) -> Interpretation:
    reading = _Reading(links, settings)
    for proposal in sorted(changes.proposals, key=lambda item: (item.number, item.branch)):
        reading.read_proposal(proposal)
    for issue in sorted(changes.issues, key=lambda item: (item.updated_at, item.number)):
        reading.read_issue(issue)
    said: list[Comment | Review] = [*changes.comments, *changes.reviews]
    for item in sorted(
        said, key=lambda item: (item.at if isinstance(item, Review) else item.updated_at, item.key)
    ):
        if isinstance(item, Review):
            reading.read_review(item)
        else:
            reading.read_comment(item)
    return Interpretation(tuple(reading.events.values()), reading.links)


def digest(*texts: str) -> str:
    return hashlib.sha256("\0".join(texts).encode("utf-8", "surrogatepass")).hexdigest()[:16]


class _Reading:
    def __init__(self, links: Links, settings: Settings) -> None:
        self.links = dict(links)
        self.events: dict[str, Event] = {}
        self._settings = settings
        self._by_issue = _index((link.issue, name) for name, link in links.items())
        self._by_proposal = _index((link.proposal, name) for name, link in links.items())
        self._by_branch = {link.branch: name for name, link in links.items() if link.branch}

    def read_proposal(self, proposal: Proposal) -> None:
        name = self._by_branch.get(proposal.branch)
        if name is None or self.links[name].status == proposal.status:
            return
        link = self.links[name]
        self.links[name] = replace(link, status=proposal.status, proposal=proposal.number or link.proposal)
        kind = {ProposalStatus.MERGED: EventKind.MERGED, ProposalStatus.CLOSED: EventKind.ABANDONED}.get(
            proposal.status
        )
        if kind is None:
            return
        commit = proposal.merge_commit or proposal.commit
        key = f"{name}/{kind}/{commit[:40]}"
        reason = "" if proposal.commit == link.commit else f"the branch was at {proposal.commit[:12]}"
        self._add(Event(key, kind, name, commit=commit, reason=reason))

    def read_issue(self, issue: Issue) -> None:
        name = self._by_issue.get(issue.number)
        wanted = issue.open and self._settings.label.lower() in issue.labels
        if name is None:
            if wanted and self._may_request(issue):
                self._open(issue)
            return
        link = self.links[name]
        if wanted and not link.followed:
            self._add(_from_issue(issue, EventKind.RESTORED, name))
        elif wanted and link.content != _content(issue):
            self._add(_from_issue(issue, EventKind.EDITED, name))
        elif not wanted and link.followed and link.status != ProposalStatus.MERGED:
            reason = "the label was removed" if issue.open else (issue.reason or "the issue was closed")
            self._add(replace(_from_issue(issue, EventKind.WITHDRAWN, name), reason=reason))
        content = _content(issue) if wanted else link.content
        self.links[name] = replace(link, followed=wanted, content=content)

    def read_comment(self, comment: Comment) -> None:
        name = self._name(comment.number)
        if name is None or not comment.by_person or _MARKER in comment.text:
            return
        said = self._said(comment.key, comment.updated_at, name, comment.author, comment.text)
        decision = _DECISION.match(said.text)
        if not decision:
            self._add(said)
            return
        verdict, commit, why = decision.groups()
        refusal = "an edited comment does not decide; write a new one" if comment.edited else ""
        self._decide(said, verdict == "approve", commit or "", why, refusal)

    def read_review(self, review: Review) -> None:
        name = self._by_proposal.get(review.number)
        if name is None:
            return
        said = self._said(review.key, review.at, name, review.author, review.text)
        self._decide(said, review.approves, review.commit, said.text, "")

    def _decide(self, said: Event, approves: bool, commit: str, why: str, refusal: str) -> None:
        delivered = self.links[said.request].commit
        if not said.person:
            refusal = "this login is not in `people`, so it cannot decide"
        elif not refusal and not commit:
            refusal = f"name the commit: /approve {delivered[:12]}"
        elif not refusal and (not delivered or not delivered.startswith(commit)):
            refusal = f"commit {commit[:12]} is not the one delivered"
        if refusal:
            self._add(replace(said, reason=f"not a decision: {refusal}"))
            return
        kind = EventKind.APPROVED if approves else EventKind.REJECTED
        self._add(replace(said, kind=kind, commit=delivered, text=why.strip()))

    def _may_request(self, issue: Issue) -> bool:
        return not self._settings.requesters or issue.author.lower() in self._settings.requesters

    def _open(self, issue: Issue) -> None:
        name = f"{self._settings.project}-issue-{issue.number}"
        link = self.links.get(name, Link(request=name))
        self.links[name] = replace(link, issue=issue.number, followed=True, content=_content(issue))
        self._by_issue[issue.number] = name
        self._add(replace(_from_issue(issue, EventKind.REQUESTED, name), key=f"{name}/requested"))

    def _name(self, number: int) -> str | None:
        return self._by_issue.get(number) or self._by_proposal.get(number)

    def _said(self, key: str, at: str, name: str, author: str, text: str) -> Event:
        return Event(
            key=f"{name}/{key}/{at}",
            kind=EventKind.COMMENTED,
            request=name,
            at=at,
            text=clean(text)[:MAX_TEXT],
            author=author,
            person=self._settings.people.get(author.lower(), ""),
        )

    def _add(self, event: Event) -> None:
        self.events.setdefault(event.key, event)


def _from_issue(issue: Issue, kind: EventKind, name: str) -> Event:
    return Event(
        key=f"{name}/{kind}/{issue.updated_at}/{_content(issue)}",
        kind=kind,
        request=name,
        at=issue.updated_at,
        title=" ".join(clean(issue.title).split())[:MAX_TEXT],
        text=clean(issue.text)[:MAX_TEXT],
        author=issue.author,
    )


def _content(issue: Issue) -> str:
    return digest(issue.title, issue.text)


def _index(pairs: Iterable[tuple[int, str]]) -> dict[int, str]:
    return {number: name for number, name in pairs if number}
