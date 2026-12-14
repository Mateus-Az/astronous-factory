"""Turns the JSON of GitHub into values. A missing or odd field raises; nothing is guessed."""

import re
from typing import Any

from astronous.delivery.host.model import Comment, Issue, Proposal, ProposalStatus, Review

Item = dict[str, Any]
VERDICTS = {"APPROVED": True, "CHANGES_REQUESTED": False}
_TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")


def read_time(value: object) -> str:
    if not isinstance(value, str) or not _TIME.fullmatch(value):
        raise ValueError(f"{value!r} is not a time")
    return value


def read_author(item: Item) -> str:
    return str(item["user"]["login"]) if item.get("user") else "ghost"


def _is_person(item: Item) -> bool:
    return bool(item.get("user")) and item["user"].get("type") == "User"


def read_issue(item: Item) -> Issue:
    return Issue(
        number=int(item["number"]),
        title=str(item["title"]),
        text=item["body"] or "",
        author=read_author(item),
        labels=tuple(sorted(str(label["name"]).lower() for label in item["labels"])),
        open=item["state"] == "open",
        updated_at=read_time(item["updated_at"]),
        reason=item.get("state_reason") or "",
    )


def read_comment(item: Item) -> Comment:
    return Comment(
        key=f"comment-{int(item['id'])}",
        number=int(item["issue_url"].rsplit("/", 1)[-1]),
        text=item["body"] or "",
        author=read_author(item),
        by_person=_is_person(item),
        updated_at=read_time(item["updated_at"]),
        edited=item["created_at"] != item["updated_at"],
    )


def read_line_comment(item: Item, number: int) -> Comment:
    return Comment(
        key=f"line-{int(item['id'])}",
        number=number,
        text=f"{item['path']}:{item.get('line') or item.get('original_line') or 0}: {item['body'] or ''}",
        author=read_author(item),
        by_person=_is_person(item),
        updated_at=read_time(item["updated_at"]),
        edited=item["created_at"] != item["updated_at"],
    )


def read_review_comment(item: Item, number: int) -> Comment:
    at = read_time(item["submitted_at"])
    return Comment(f"review-{int(item['id'])}", number, item["body"], read_author(item), _is_person(item), at)


def read_review(item: Item, number: int) -> Review:
    return Review(
        key=f"review-{int(item['id'])}",
        number=number,
        author=read_author(item),
        approves=VERDICTS[item["state"]],
        commit=item["commit_id"] or "",
        text=item["body"] or "",
        at=read_time(item["submitted_at"]),
    )


def read_proposal(item: Item) -> Proposal:
    merged = bool(item.get("merged") or item.get("merged_at"))
    status = ProposalStatus.MERGED if merged else ProposalStatus(item["state"])
    return Proposal(
        branch=str(item["head"]["ref"]),
        status=status,
        number=int(item["number"]),
        commit=str(item["head"]["sha"]),
        merge_commit=(item.get("merge_commit_sha") or "") if merged else "",
        url=str(item["html_url"]),
    )
