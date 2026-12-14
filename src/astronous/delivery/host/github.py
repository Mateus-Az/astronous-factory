"""GitHub through its REST API. One feed of issues and one of comments answer "what changed" for a whole repository."""

import email.utils
from collections.abc import Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime

from astronous.common.clock import Clock
from astronous.delivery.host.git import Remote
from astronous.delivery.host.github_form import (
    VERDICTS,
    Item,
    read_author,
    read_comment,
    read_issue,
    read_line_comment,
    read_proposal,
    read_review,
    read_review_comment,
    read_time,
)
from astronous.delivery.host.http import Answer, Api, RefusedError
from astronous.delivery.host.model import (
    Changes,
    Check,
    Comment,
    Cursor,
    Draft,
    HostError,
    Link,
    Note,
    Proposal,
    ProposalStatus,
    Result,
    Review,
)
from astronous.delivery.host.render import marker, replace_block

PAGE = 100
PAGES_PER_FEED = 5
PAGES_PER_OBJECT = 20
CONTEXT = "astronous"
_SLACK = 60.0
_STATES = {Result.PENDING: "pending", Result.PASSED: "success", Result.FAILED: "failure"}


@dataclass(frozen=True)
class Repository:
    name: str
    """`owner/name`."""
    base: str
    label: str
    draft: bool = True
    login: str = ""
    """The account of the token; asked from the host when empty."""


@dataclass(frozen=True)
class _Feed:
    items: tuple[Item, ...]
    since: str
    etag: str
    complete: bool


@contextmanager
def _expected_form() -> Iterator[None]:
    try:
        yield
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        raise HostError(f"GitHub gave an answer in an unexpected form: {error!r}"[:300]) from error


class GitHub:
    def __init__(self, api: Api, remote: Remote, repository: Repository, clock: Clock) -> None:
        self._api = api
        self._remote = remote
        self._repository = repository
        self._clock = clock
        self._root = f"/repos/{repository.name}"
        self._login = repository.login.lower()

    @_expected_form()
    def changes(self, cursor: Cursor, links: Sequence[Link]) -> Changes:
        """Read what changed since the cursor. The first time, read every open issue with the label."""
        started = cursor.get("started") or self._start()
        first = cursor.get("first_pass", "yes") == "yes"
        label = self._repository.label
        chosen = {"labels": label, "state": "open"} if first else {"state": "all"}
        issues = self._feed(
            f"{self._root}/issues", chosen, cursor.get("issues", ""), cursor.get("issues_etag", "")
        )
        comments = self._feed(
            f"{self._root}/issues/comments",
            {},
            cursor.get("comments") or started,
            cursor.get("comments_etag", ""),
        )
        first_ends = first and issues.complete
        plain = [item for item in issues.items if "pull_request" not in item]
        pulls = [item for item in issues.items if "pull_request" in item]
        proposals, reviews, said = self._read_pulls(pulls, links)
        written = [read_comment(item) for item in comments.items]
        return Changes(
            cursor={
                "started": started,
                "first_pass": "no" if issues.complete or not first else "yes",
                "issues": started if first_ends else issues.since,
                "issues_etag": "" if first_ends else issues.etag,
                "comments": comments.since,
                "comments_etag": comments.etag,
            },
            issues=tuple(read_issue(item) for item in plain),
            comments=(*written, *self._earlier_comments(plain, links), *said),
            reviews=tuple(reviews),
            proposals=tuple(proposals),
            complete=issues.complete and comments.complete,
        )

    def push(self, branch: str, commit: str, ours: Collection[str]) -> None:
        self._remote.push_commit(branch, commit, ours)

    @_expected_form()
    def propose(self, draft: Draft, number: int) -> Proposal:
        """Create the pull request, or update the factory's part of its text."""
        found = self._api.get(f"{self._root}/pulls/{number}").data if number else self._find_pull(draft)
        if not found:
            return self._create_pull(draft)
        proposal = read_proposal(found)
        body = replace_block(found["body"] or "", draft.request, draft.body)
        if proposal.status is ProposalStatus.OPEN and body != (found["body"] or ""):
            self._api.send("PATCH", f"{self._root}/pulls/{proposal.number}", {"body": body})
        return proposal

    @_expected_form()
    def report(self, check: Check) -> None:
        state = _STATES[check.result]
        path = f"{self._root}/commits/{check.commit}/status"
        shown = self._api.get(path, {"per_page": PAGE}).data["statuses"]
        if any(
            (item["context"], item["state"], item["description"]) == (CONTEXT, state, check.note)
            for item in shown
        ):
            return
        status = {"context": CONTEXT, "state": state, "description": check.note}
        self._api.send("POST", f"{self._root}/statuses/{check.commit}", status)

    @_expected_form()
    def comment(self, note: Note, comment: int) -> int:
        """Write or update the only comment the factory keeps about a request, and return its id."""
        if comment:
            try:
                self._api.send("PATCH", f"{self._root}/issues/comments/{comment}", {"body": note.body})
                return comment
            except RefusedError as error:
                if error.status != 404:
                    raise
        found = self._find_comment(note)
        if found is None:
            answer = self._api.send(
                "POST", f"{self._root}/issues/{note.number}/comments", {"body": note.body}
            )
            return int(answer.data["id"])
        if found["body"] != note.body:
            self._api.send("PATCH", f"{self._root}/issues/comments/{found['id']}", {"body": note.body})
        return int(found["id"])

    def _start(self) -> str:
        """Return the host's time, less a margin, so that no clock difference hides a change."""
        told = self._api.get(self._root).headers.get("Date", "")
        try:
            seconds = email.utils.parsedate_to_datetime(told).timestamp()
        except (TypeError, ValueError):
            seconds = self._clock()
        return datetime.fromtimestamp(seconds - _SLACK, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    def _feed(self, path: str, chosen: Mapping[str, str], since: str, etag: str) -> _Feed:
        """Read a list in order of change.

        It moves `since` instead of counting pages, because an item that changes while the list is read moves to its
        end and would push another one across the border of two pages, unseen.
        """
        items: dict[tuple[int, str], Item] = {}
        asked, address = since, ""
        for _ in range(PAGES_PER_FEED):
            query: dict[str, str | int] = {**chosen, "sort": "updated", "direction": "asc", "per_page": PAGE}
            if asked:
                query["since"] = asked
            answer = self._api.get(address or path, None if address else query, "" if address else etag)
            if answer.status == 304:
                return _Feed(tuple(items.values()), since, etag, True)
            for item in answer.data:
                items[int(item["id"]), read_time(item["updated_at"])] = item
            since = max([since, *(item["updated_at"] for item in answer.data)])
            if not answer.next:
                kept = answer.headers.get("ETag", "") if since == asked and not address else ""
                return _Feed(tuple(items.values()), since, kept, True)
            address = answer.next if since == asked else ""
            asked, etag = since, ""
        if address:
            raise HostError(
                f"{path}: more than {PAGES_PER_FEED * PAGE} items changed in the same second, at {since}"
            )
        return _Feed(tuple(items.values()), since, "", False)

    def _all(self, path: str, query: Mapping[str, str | int] | None = None) -> Iterator[Item]:
        # LIMIT: the first 2,000 items of one issue or pull request; raise PAGES_PER_OBJECT if one ever has more.
        answer: Answer = self._api.get(path, {**(query or {}), "per_page": PAGE})
        for _ in range(PAGES_PER_OBJECT):
            yield from answer.data
            if not answer.next:
                return
            answer = self._api.get(answer.next)

    def _earlier_comments(self, issues: Sequence[Item], links: Sequence[Link]) -> list[Comment]:
        """Return what was said on an issue before the factory followed it."""
        known = {link.issue for link in links}
        label = self._repository.label.lower()
        found = []
        for item in issues:
            issue = read_issue(item)
            if item["comments"] and issue.open and label in issue.labels and issue.number not in known:
                path = f"{self._root}/issues/{issue.number}/comments"
                found += [read_comment(comment) for comment in self._all(path)]
        return found

    def _read_pulls(
        self, changed: Sequence[Item], links: Sequence[Link]
    ) -> tuple[list[Proposal], list[Review], list[Comment]]:
        ours = {link.proposal for link in links if link.proposal}
        proposals, reviews, comments = [], [], []
        for item in changed:
            if item["number"] in ours:
                proposal, judged, said = self._pull(int(item["number"]))
                proposals.append(proposal)
                reviews += judged
                comments += said
        return proposals, reviews, comments

    def _pull(self, number: int) -> tuple[Proposal, list[Review], list[Comment]]:
        path = f"{self._root}/pulls/{number}"
        proposal = read_proposal(self._api.get(path).data)
        reviews, comments = [], []
        for item in self._all(f"{path}/reviews"):
            if item["state"] in VERDICTS:
                reviews.append(read_review(item, number))
            elif item["state"] == "COMMENTED" and item["body"]:
                comments.append(read_review_comment(item, number))
        comments += [read_line_comment(item, number) for item in self._all(f"{path}/comments")]
        return proposal, reviews, comments

    def _find_pull(self, draft: Draft) -> Item | None:
        owner = self._repository.name.split("/")[0]
        pulls = self._all(f"{self._root}/pulls", {"head": f"{owner}:{draft.branch}", "state": "all"})
        return next((pull for pull in pulls if marker(draft.request) in (pull["body"] or "")), None)

    def _create_pull(self, draft: Draft) -> Proposal:
        wanted = {
            "title": draft.title,
            "head": draft.branch,
            "base": self._repository.base,
            "body": draft.body,
        }
        answer = self._api.send("POST", f"{self._root}/pulls", {**wanted, "draft": self._repository.draft})
        return read_proposal(answer.data)

    def _find_comment(self, note: Note) -> Item | None:
        if not self._login:
            self._login = str(self._api.get("/user").data["login"]).lower()
        for item in self._all(f"{self._root}/issues/{note.number}/comments"):
            if (item["body"] or "").startswith(marker(note.request)) and read_author(
                item
            ).lower() == self._login:
                return item
        return None
