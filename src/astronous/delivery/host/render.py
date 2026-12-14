"""Writes the texts people read on the host. Pure.

Evidence comes from agents, so it is untrusted here too: it must not notify people, close issues or pretend to be
a block of the factory.
"""

import re
from collections.abc import Callable

from astronous.delivery.host.model import Delivery, Link, Result

Mask = Callable[[str], str]
MAX_BODY = 60_000
MAX_STATUS = 140
MAX_TITLE = 200
MAX_CELL = 500
_INVISIBLE = "​"
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f‪-‮⁦-⁩]")
_WORDS = {Result.PENDING: "in progress", Result.PASSED: "passed", Result.FAILED: "failed"}


def clean(text: str) -> str:
    """Remove control and direction characters, which can hide text from a person."""
    return _CONTROL.sub("", text.replace("\r\n", "\n"))


def harmless(text: str) -> str:
    """Keep a text readable while it can no longer mention, reference, close or hide anything on the host."""
    return _without_references(clean(text)).replace("<", "&lt;")


def _without_references(text: str) -> str:
    text = re.sub(r"@(?=\w)", f"@{_INVISIBLE}", text)
    text = re.sub(r"#(?=\d)", f"#{_INVISIBLE}", text)
    text = re.sub(r"(?i)\b(gh-)(?=\d)", rf"\1{_INVISIBLE}", text)
    return re.sub(r"(?i)\b(clos|fix|resolv)(?=\w*:?\s+https?:)", rf"\1{_INVISIBLE}", text)


def marker(request: str) -> str:
    return f"<!-- astronous:begin {request} -->"


def proposal_body(delivery: Delivery, link: Link, mask: Mask) -> str:
    parts = [harmless(mask(delivery.summary))]
    if link.issue:
        parts.append(f"Closes #{link.issue}")
    parts += [_evidence(delivery, mask), f"Commit `{delivery.commit}` · request `{delivery.request}`"]
    parts.append(
        f"To decide here, review this pull request or comment `/approve {delivery.commit[:12]}` "
        f"or `/reject {delivery.commit[:12]} why`."
    )
    return _block(delivery.request, parts)


def comment_body(delivery: Delivery, link: Link, mask: Mask) -> str:
    parts = [f"**Request `{delivery.request}`: {_WORDS[delivery.result]}**", harmless(mask(delivery.note))]
    if link.proposal and link.issue:
        parts.append(f"Pull request: #{link.proposal}")
    return _block(delivery.request, parts)


def title(delivery: Delivery, mask: Mask) -> str:
    return _one_line(_without_references(clean(mask(delivery.title))), MAX_TITLE)


def status_note(delivery: Delivery, mask: Mask) -> str:
    return _one_line(clean(mask(delivery.note)), MAX_STATUS) or _WORDS[delivery.result]


def replace_block(text: str, request: str, block: str) -> str:
    """Put the new block where the old one is, keeping what a person wrote around it."""
    start = text.find(marker(request))
    end = text.find(_END, start)
    if start < 0:
        return block
    if end < 0:
        return text[:start] + block
    return text[:start] + block + text[end + len(_END) :]


_END = "<!-- astronous:end -->"


def _block(request: str, parts: list[str]) -> str:
    body = "\n\n".join(part for part in parts if part)
    if len(body) > MAX_BODY:
        body = body[:MAX_BODY] + "\n\n(shortened: the full evidence is in the factory)"
    return f"{marker(request)}\n{body}\n{_END}"


def _evidence(delivery: Delivery, mask: Mask) -> str:
    if not delivery.evidence:
        return "No evidence was recorded."
    rows = ["| Evidence | Result | Detail |", "|---|---|---|"]
    for item in delivery.evidence:
        cells = [item.name, _WORDS[item.result], f"{item.detail} {item.url}".strip()]
        rows.append(f"| {' | '.join(_cell(mask(cell)) for cell in cells)} |")
    return "\n".join(rows)


def _cell(text: str) -> str:
    return _one_line(harmless(text), MAX_CELL).replace("\\", "\\\\").replace("|", "\\|")


def _one_line(text: str, limit: int) -> str:
    line = " ".join(text.split())
    return line if len(line) <= limit else line[: limit - 1] + "…"
