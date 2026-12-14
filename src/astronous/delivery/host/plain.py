"""A Git repository without a host: work is a branch, and what people read is a text kept under its own ref.

There are no issues and no identities, so requests and approvals come from the factory itself.
Read a text with `git fetch REMOTE refs/astronous/REQUEST/proposal && git show FETCH_HEAD`.
"""

from collections.abc import Collection, Sequence

from astronous.delivery.host.git import Remote
from astronous.delivery.host.model import (
    Changes,
    Check,
    Cursor,
    Draft,
    Link,
    Note,
    Proposal,
    ProposalStatus,
)


class PlainGit:
    def __init__(self, remote: Remote, base: str, branch_prefix: str) -> None:
        self._remote = remote
        self._base = base
        self._prefix = branch_prefix

    def changes(self, cursor: Cursor, links: Sequence[Link]) -> Changes:
        """Report each delivered commit that reached the base, and each branch that was removed before that."""
        base = f"refs/heads/{self._base}"
        tips = self._remote.tips(base, f"refs/heads/{self._prefix}*")
        followed = [link for link in links if link.pushed and not link.ended]
        moved = tips.get(base, "") != cursor.get("base", "")
        removed = [link for link in followed if f"refs/heads/{link.branch}" not in tips]
        if base in tips and (removed or (moved and followed)):
            self._remote.fetch_base(self._base)
        found = []
        for link in followed if moved else removed:
            if base in tips and self._remote.base_contains(link.commit):
                found.append(_proposal(link, ProposalStatus.MERGED))
            elif link in removed:
                found.append(_proposal(link, ProposalStatus.CLOSED))
        return Changes(cursor={"base": tips.get(base, "")}, proposals=tuple(found))

    def push(self, branch: str, commit: str, ours: Collection[str]) -> None:
        self._remote.push_commit(branch, commit, ours)

    def propose(self, draft: Draft, number: int) -> Proposal:
        self._write(draft.request, "proposal", f"# {draft.title}\n\n{draft.body}\n")
        self._remote.fetch_base(self._base)
        if self._remote.base_contains(draft.commit):
            return Proposal(draft.branch, ProposalStatus.MERGED, 0, draft.commit, draft.commit)
        return Proposal(draft.branch, ProposalStatus.OPEN, 0, draft.commit)

    def report(self, check: Check) -> None:
        self._write(check.request, "check", f"{check.commit} {check.result}: {check.note}\n")

    def comment(self, note: Note, comment: int) -> int:
        self._write(note.request, "comment", f"{note.body}\n")
        return 0

    def _write(self, request: str, name: str, text: str) -> None:
        self._remote.push_text(f"refs/astronous/{request}/{name}", text)


def _proposal(link: Link, status: ProposalStatus) -> Proposal:
    merged = link.commit if status is ProposalStatus.MERGED else ""
    return Proposal(link.branch, status, link.proposal, link.commit, merged)
