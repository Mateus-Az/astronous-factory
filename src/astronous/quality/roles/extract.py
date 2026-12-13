"""Finds the verdict inside the raw output of an agent, which may carry prose and code fences."""

import json
from typing import Any


def extract_verdict(raw: str) -> dict[str, Any] | None:
    """Return the last JSON object that has a `verdict` key, or None when there is none."""
    decoder = json.JSONDecoder()
    found: dict[str, Any] | None = None
    position = raw.find("{")
    while position >= 0:
        try:
            value, length = decoder.raw_decode(raw[position:])
        except ValueError:
            position = raw.find("{", position + 1)
            continue
        if isinstance(value, dict) and "verdict" in value:
            found = value
        position = raw.find("{", position + length)
    return found
