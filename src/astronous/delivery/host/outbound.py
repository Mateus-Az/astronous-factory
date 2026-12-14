"""Compares what the host should show with what was sent, and names the writes that are missing. Pure."""

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

from astronous.delivery.host import render
from astronous.delivery.host.inbound import digest
from astronous.delivery.host.model import Delivery, Link
from astronous.delivery.host.settings import Settings


class StepKind(StrEnum):
    PUSH = "push"
    PROPOSE = "propose"
    CHECK = "check"
    COMMENT = "comment"


ORDER: Sequence[StepKind] = tuple(StepKind)


@dataclass(frozen=True)
class Step:
    """One write the host needs. The digest says whether it was already done."""

    kind: StepKind
    request: str
    target: str
    digest: str
    title: str = ""
    body: str = ""


def missing_step(kind: StepKind, delivery: Delivery, link: Link, work: "Work") -> Step | None:
    """Return the write of this kind, or None when there is nothing to write or it was already sent."""
    if kind is not StepKind.COMMENT and (not delivery.commit or link.ended):
        return None
    step = _BUILDERS[kind](delivery, link, work)
    return step if step and link.sent.get(kind) != step.digest else None


@dataclass(frozen=True)
class Work:
    settings: Settings
    mask: render.Mask


def _push(delivery: Delivery, link: Link, work: Work) -> Step:
    branch = work.settings.branch(delivery.request)
    return Step(
        StepKind.PUSH, delivery.request, branch, digest(branch, delivery.commit), body=delivery.commit
    )


def _propose(delivery: Delivery, link: Link, work: Work) -> Step:
    title, body = render.title(delivery, work.mask), render.proposal_body(delivery, link, work.mask)
    target = f"{work.settings.branch(delivery.request)} into {work.settings.base}"
    return Step(StepKind.PROPOSE, delivery.request, target, digest(body), title, body)


def _check(delivery: Delivery, link: Link, work: Work) -> Step:
    note = render.status_note(delivery, work.mask)
    sent = digest(delivery.commit, delivery.result, note)
    return Step(StepKind.CHECK, delivery.request, delivery.commit, sent, delivery.result, note)


def _comment(delivery: Delivery, link: Link, work: Work) -> Step | None:
    if not link.issue and not delivery.commit:
        return None
    number = link.issue or link.proposal
    body = render.comment_body(delivery, link, work.mask)
    return Step(
        StepKind.COMMENT,
        delivery.request,
        f"#{number}" if number else "the pull request",
        digest(str(number), body),
        body=body,
    )


_BUILDERS = {
    StepKind.PUSH: _push,
    StepKind.PROPOSE: _propose,
    StepKind.CHECK: _check,
    StepKind.COMMENT: _comment,
}
