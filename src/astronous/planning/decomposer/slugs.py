"""Small text helpers shared by validation and planning."""

import hashlib
import re
import unicodedata

ID_PATTERN = re.compile(r"[a-z0-9][a-z0-9-]*")
_MAX_SLUG = 40
_DIGEST = 8


def slugify(text: str) -> str:
    """Turn a title into a task id: ASCII, lowercase, words joined by hyphens.

    Letters that ASCII cannot hold add a short digest of the title, so two titles in another script never share an id.
    """
    decomposed = unicodedata.normalize("NFKD", text)
    ascii_text = decomposed.encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-")[:_MAX_SLUG].strip("-") or "slice"
    if any(char.isalnum() and not char.isascii() for char in decomposed):
        return f"{slug}-{hashlib.sha256(text.encode()).hexdigest()[:_DIGEST]}"
    return slug
