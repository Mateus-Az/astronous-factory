"""Turns what sent work back into lesson proposals. Pure: rows in, raw lessons out; a person decides which ones count."""

import hashlib
import re
from collections.abc import Mapping, Sequence
from typing import Any

from astronous.knowledge.lessons.extract import find_paths
from astronous.knowledge.lessons.text import clean, stable_slug

_MAX_FILES = 6
_MAX_RULE = 240
_TELLING = re.compile(r"error|fail|assert|exception|expected|panic", re.IGNORECASE)
_CHANGES_EACH_TIME = re.compile(r"0x[0-9a-f]+|\d+|(?:\b[A-Za-z]:)?/\S+/")
"""Numbers, addresses and folders, which differ between two runs of one failure."""
_ID_CHARS = 60


def from_check(job: str, key: str, reason: str, files: Sequence[str]) -> list[dict[str, Any]]:
    """Propose a lesson for a red gate or test, about the files it names among those that were changed."""
    _, _, printed = reason.partition("\n")
    lines = [line.strip() for line in (printed or reason).splitlines() if line.strip()]
    line = next((line for line in lines if _TELLING.search(line)), lines[0] if lines else "")
    if not line:
        return []
    named = [file for file in files if any(file.endswith(found) for found in find_paths(printed))]
    cause = " ".join(_CHANGES_EACH_TIME.sub(" ", line.replace("\\", "/")).split())
    return _with_scope(
        key,
        named or files,
        {
            "id": f"auto-{stable_slug(f'{job} {cause}', _ID_CHARS - 5)}",
            "title": f"{job}: {line}",
            "symptom": reason,
            "rule": clean(f"Before you deliver, check that `{job}` does not end with: {line}", _MAX_RULE),
        },
    )


def from_findings(key: str, findings: object, files: Sequence[str]) -> list[dict[str, Any]]:
    """Propose one lesson for each finding of a review, about the file it names."""
    raws = []
    for number, finding in enumerate(findings if isinstance(findings, list) else ()):
        parts = finding if isinstance(finding, Mapping) else {"problem": finding}
        problem = str(parts.get("problem") or parts.get("claim") or "")
        own = [str(parts["file"])] if parts.get("file") else files
        raws += _with_scope(
            f"{key}#{number}",
            own,
            {
                "title": problem,
                "symptom": problem,
                "rule": clean(": ".join(filter(None, (problem, str(parts.get("fix") or "")))), _MAX_RULE),
            },
        )
    return raws


def from_note(key: str, note: str, files: Sequence[str]) -> list[dict[str, Any]]:
    """Propose what a person wrote when they sent work back."""
    return _with_scope(key, files, {"title": note, "symptom": note, "rule": clean(note, _MAX_RULE)})


def _with_scope(key: str, files: Sequence[str], raw: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Without a file a lesson would reach nobody, or everybody."""
    if not files:
        return []
    source = hashlib.sha256(key.encode()).hexdigest()[:16]
    scope = {"files": list(files[:_MAX_FILES]), "level": "warning", "source_id": source, "automatic": True}
    return [{**raw, **scope}]
