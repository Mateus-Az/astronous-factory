"""Finds the verdict inside the raw output of an agent, which may carry prose and code fences."""

import json
import re
from typing import Any

_OBJECT_START = re.compile(r'\{\s*["}]')


def extract_verdict(raw: str) -> dict[str, Any] | None:
    """Return the last JSON object that has a `verdict` key, or None when there is none."""
    decoder = json.JSONDecoder()
    found: dict[str, Any] | None = None
    start = _OBJECT_START.search(raw)
    while start:
        try:
            value, end = decoder.raw_decode(raw, start.start())
        except (
            ValueError,
            RecursionError,
        ):  # Text that only looks like JSON, or nests deeper than Python reads.
            start = _OBJECT_START.search(raw, start.start() + 1)
            continue
        if isinstance(value, dict) and "verdict" in value:
            found = value
        start = _OBJECT_START.search(raw, end)
    return found
