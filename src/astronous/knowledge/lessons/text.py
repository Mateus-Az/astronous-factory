"""Text helpers: folding for search, and sanitizing for text that comes from logs and deliveries."""

import re
import unicodedata
from collections.abc import Collection

_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def fold(text: object) -> str:
    """Lower-case and remove accents, so "Cafe" and "café" match."""
    decomposed = unicodedata.normalize("NFD", str(text).lower())
    return "".join(char for char in decomposed if not unicodedata.combining(char))


def clean(text: object, limit: int = 300) -> str:
    """Make untrusted text safe to quote: no control characters, one line, bounded length."""
    one_line = " ".join(_CONTROL.sub(" ", str(text or "")).split())
    return one_line if len(one_line) <= limit else one_line[: limit - 3] + "..."


def words(text: str) -> frozenset[str]:
    """Return the distinct folded words of three or more letters."""
    return frozenset(re.findall(r"\w{3,}", fold(text)))


def slugify(text: str, taken: Collection[str]) -> str:
    """Return a short identifier made from `text` that is not in `taken`."""
    base = "-".join(re.findall(r"[a-z0-9]+", fold(text)))[:40].strip("-") or "lesson"
    candidate, number = base, 1
    while candidate in taken:
        number += 1
        candidate = f"{base}-{number}"
    return candidate
