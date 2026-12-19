"""Text hygiene: cutting to a byte budget, hiding secrets, keeping private paths out. Pure functions."""

import fnmatch
import re
import unicodedata
from collections.abc import Iterable, Mapping
from pathlib import PurePath

from astronous.planning.context_pack.model import Keep

ALWAYS_DENIED = (
    ".env*",
    "auth.json",
    "*credentials*.json",
    "*.pem",
    "*.key",
    "*.p12",
    "id_rsa*",
    "id_ed25519*",
)
WORD_JOINER = "⁠"
_PRIVATE_KEY = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S
)
# The name around the keyword is bounded and possessive: without it a long word costs time quadratic in its length.
_ASSIGNED_SECRET = re.compile(
    r"(?i)((?:api[_-]?key|token|passw(?:or)?d|secret)[\w.-]{0,64}+(?:\s*=\s*|[\"']?\s*:\s*(?=[\"'])))([\"']?)[^\s\"',;]{3,}"
)
_KNOWN_PREFIX = re.compile(r"\b(?:ghp_|sk-|xox[bp]-|AKIA)[A-Za-z0-9_-]{16,}")
_LONG_BASE64 = re.compile(r"[A-Za-z0-9+/]{120,}={0,2}")
_LONE_COMMAND = re.compile(r"(?m)(^|\s)/([A-Za-z][\w-]*)(?=\s|$)")


def size(text: str) -> int:
    """Length in UTF-8 bytes, the unit of every budget."""
    return len(text.encode("utf-8"))


def cut_text(text: str, limit: int, keep: Keep = "head") -> str:
    """Return `text` within `limit` bytes, with a marker saying how much was dropped.

    `keep="tail"` drops the start: the end of a log is where the diagnosis is. A multibyte
    character is dropped whole, never split.
    """
    if size(text) <= limit:
        return text
    marker = f"[… {len(text)} characters in the original, cut …]"
    room = limit - size(marker) - 1
    if room <= 0:
        return marker.encode("utf-8")[:limit].decode("utf-8", errors="ignore")
    data = text.encode("utf-8")
    if keep == "head":
        return data[:room].decode("utf-8", errors="ignore") + "\n" + marker
    return marker + "\n" + data[len(data) - room :].decode("utf-8", errors="ignore")


def is_denied(path: str, extra_patterns: Iterable[str] = ()) -> bool:
    """True for a path that must never be read or listed: secrets, extra patterns, or a `..` escape."""
    parts = PurePath(path)
    if ".." in parts.parts:
        return True
    return any(
        fnmatch.fnmatch(parts.name, pattern) or fnmatch.fnmatch(path, pattern)
        for pattern in (*ALWAYS_DENIED, *extra_patterns)
    )


def hide_secrets(text: str) -> str:
    """Replace private keys, assigned secrets, well-known token prefixes and long base64 blocks."""
    text = _PRIVATE_KEY.sub("[private key hidden]", text)
    text = _ASSIGNED_SECRET.sub(lambda match: f"{match[1]}{match[2]}[hidden]", text)
    text = _KNOWN_PREFIX.sub("[secret hidden]", text)
    return _LONG_BASE64.sub("[base64 block omitted]", text)


def neutralize_commands(text: str) -> str:
    """Put an invisible joiner after the slash of a lone `/word`, so a client does not run it as a command.

    Paths (`/a/b`) and URLs are left alone: the word must stand between whitespace.
    """
    return _LONE_COMMAND.sub(lambda match: f"{match[1]}/{WORD_JOINER}{match[2]}", text)


def mask_prefixes(text: str, prefixes: Mapping[str, str]) -> str:
    """Replace each private path prefix by its label; the longest prefix wins.

    A prefix matches whole path names only: `/work/dev` does not match `/work/dev2`. A prefix with no name in it
    (`/`, `.`) is ignored, since it would match everything.
    """
    for prefix in sorted(prefixes, key=len, reverse=True):
        if prefix.strip("/.\\"):
            pattern = rf"(?<![\w.-]){_any_spelling(prefix)}(?![\w-])"
            text = re.sub(pattern, prefixes[prefix].replace("\\", "\\\\"), text)
    return text


def _any_spelling(prefix: str) -> str:
    """Match a Windows folder as each program prints it: `C:\\a`, `c:/a`, the `C:\\\\a` of JSON and the `/c/a` of Git Bash."""
    if not re.match(r"[A-Za-z]:[\\/]+[^\\/]", prefix):
        return re.escape(prefix)
    names = [re.escape(name) for name in re.split(r"[\\/]+", prefix[2:]) if name]
    below = "".join(r"[\\/]+" + name for name in names)
    return f"(?i:(?:{prefix[0]}:|/{prefix[0]}){below})"


def fold(text: str) -> str:
    """Lower case without accents, to compare words written in any language; other scripts are kept."""
    decomposed = unicodedata.normalize("NFD", text.lower())
    return "".join(char for char in decomposed if unicodedata.category(char) != "Mn")
