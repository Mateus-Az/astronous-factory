"""Makes text safe to leave the factory: no secret, no code, bounded length. It only removes; it never adds facts."""

import re

HIDDEN = "[hidden]"
_FENCE = re.compile(r"```.*?(?:```|\Z)", re.DOTALL)
_PRIVATE_KEY = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.DOTALL
)
_INLINE = re.compile(r"`[^`\n]*`?")
_ASSIGNMENT = re.compile(
    r"(?i)\b((?:password|passwd|secret|token|api[_-]?key|apikey|authorization|credential|private[_-]?key)s?)\b(\s*[:=]\s*)\S+"
)
_SCHEME = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}")
_URL_USER = re.compile(r"(?i)([a-z][a-z0-9+.-]*://)[^\s/@]+@")
_URL_PARAM = re.compile(r"(?i)([?&](?:token|key|sig|signature|secret|password|auth|code)=)[^&\s]+")
_KNOWN = re.compile(
    r"\b(?:AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{20,}|xox[abp]-[A-Za-z0-9-]{10,}|sk-[A-Za-z0-9_-]{16,}"
    r"|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,})"
)
_OPAQUE = re.compile(r"\b(?:[A-Fa-f0-9]{32,}|[A-Za-z0-9+/_-]{40,}={0,2})\b")
_CODE_LINE = re.compile(
    r"^(?:\s{4,}\S|\t|\$ |>>> |diff --git |@@ |\+\+\+ |--- |(?:def|class|import|from|return|function|const|var|let)\s.*[:{(;]\s*$)"
    r"|[{};]\s*$"
)
_SPACE = re.compile(r"\s+")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def scrub(text: str, max_chars: int) -> str:
    """Return `text` without code, secrets or control characters, on one line, at most `max_chars` long."""
    without_blocks = _INLINE.sub(" ", _FENCE.sub(" ", _PRIVATE_KEY.sub(HIDDEN, text)))
    prose = " ".join(line for line in without_blocks.splitlines() if not _CODE_LINE.search(line))
    return _truncate(_SPACE.sub(" ", _CONTROL.sub(" ", hide_secrets(prose))).strip(), max_chars)


def hide_secrets(text: str) -> str:
    hidden = _SCHEME.sub(lambda found: f"{found.group(1)} {HIDDEN}", text)
    hidden = _ASSIGNMENT.sub(lambda found: f"{found.group(1)}{found.group(2)}{HIDDEN}", hidden)
    hidden = _URL_USER.sub(lambda found: f"{found.group(1)}{HIDDEN}@", hidden)
    hidden = _URL_PARAM.sub(lambda found: f"{found.group(1)}{HIDDEN}", hidden)
    return _OPAQUE.sub(HIDDEN, _KNOWN.sub(HIDDEN, hidden))


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(limit - 3, 0)].rstrip() + "..."
