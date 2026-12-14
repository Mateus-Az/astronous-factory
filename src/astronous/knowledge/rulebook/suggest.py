"""Reads a sentence and proposes the check that would enforce it, so nobody has to know the check exists. Pure."""

import re
from dataclasses import dataclass

from astronous.knowledge.rulebook.globs import check_pattern

_READ_CHARS = 500
"""A sentence is short; the patterns below would take too long on a long text made to slow them."""
_NEVER = r"\b(?:never|do not|don't|avoid|no|must not|without|forbidden)\b"
_ALWAYS = r"\b(?:must|always|every|each|all)\b"
_CODE = r"`([^`\n]{2,120})`"
_LIMIT = re.compile(
    r"(?:at most|no more than|up to|maximum(?: of)?|max|under|below|longer than|over|larger than|more than)\s+"
    r"(\d{1,7}\s*(?:lines|KB|MB|bytes))\b",
    re.IGNORECASE,
)
_PASSES = re.compile(
    rf"\b(?:run|pass|passes|succeeds?)\b[^.`]*{_CODE}|{_CODE}[^.`]*\b(?:pass|passes|succeeds?)\b", re.I
)
_UNTOUCHED = re.compile(rf"{_NEVER}[^.`]*\b(?:change|edit|touch|modify|delete)\b[^.`]*{_CODE}", re.IGNORECASE)
_FORBIDDEN = re.compile(rf"{_NEVER}[^.`]*{_CODE}", re.IGNORECASE)
_REQUIRED = re.compile(rf"{_ALWAYS}[^.`]*\bfiles?\b[^.`]*{_CODE}", re.IGNORECASE)


@dataclass(frozen=True)
class Suggestion:
    kind: str
    """One of `CHECK_KINDS`, which is also the option of the command line."""
    value: str


def suggest(text: str) -> Suggestion | None:
    """Return the check hidden in a sentence, or None. Code has to be between backquotes to be recognized."""
    text = text[:_READ_CHARS]
    if found := _LIMIT.search(text):
        return Suggestion("max_size", found[1])
    if (found := _UNTOUCHED.search(text)) and not check_pattern(found[1]):
        return Suggestion("forbid_path", found[1])
    if found := _FORBIDDEN.search(text):
        return Suggestion("forbid", _literal(found[1]))
    if (found := _PASSES.search(text)) and " " in (found[1] or found[2]):
        return Suggestion("command", found[1] or found[2])
    if found := _REQUIRED.search(text):
        return Suggestion("require", _literal(found[1]))
    return None


def _literal(code: str) -> str:
    """Write code as a pattern that does not fit inside a longer word."""
    start = r"\b" if re.match(r"\w", code) else ""
    end = r"\b" if re.search(r"\w\Z", code) else ""
    return start + re.escape(code).replace(r"\ ", " ") + end
