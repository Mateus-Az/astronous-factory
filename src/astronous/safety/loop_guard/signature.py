"""Turns text into signatures that stay equal when only the noise changes."""

import hashlib
import re
from itertools import islice

from astronous.safety.loop_guard.config import Config

# LIMIT: only the first 20000 characters are compared, so one huge output cannot make a check slow; lift it if
# distinct outputs share a long identical prefix.
MAX_COMPARED_CHARS = 20_000


def signature(value: object, length: int = 12) -> str:
    """Return a short stable hash of `value`."""
    return hashlib.sha256(str(value).encode("utf-8", "surrogatepass")).hexdigest()[:length]


def normalize(text: str, config: Config) -> str:
    """Replace the configured noise by `#`, collapse spaces and lower the case."""
    text = text[:MAX_COMPARED_CHARS]
    for pattern in config.noise:
        text = pattern.sub("#", text)
    return re.sub(r"\s+", " ", text).strip().lower()


def error_signature(text: str, config: Config) -> str:
    """Identify an error by its first two error lines, or by its last line when none looks like one."""
    lines = [line for line in text.splitlines() if line.strip()]
    errors = (line for line in lines if config.error_line.search(line) and not config.clean_line.search(line))
    return signature(normalize(" | ".join(list(islice(errors, 2)) or lines[-1:]), config))
