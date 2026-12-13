"""Files the guard reads and writes: the denial log and the per-task scope files. All I/O of the module lives here."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from astronous.common.errors import StateError
from astronous.common.files import append_line, read_json
from astronous.common.paths import home
from astronous.safety.guard.model import Scope

TASK_ID = re.compile(r"\w[\w.-]*")
SHORT = 80
_TAIL_BYTES = 256_000
_SECRET_ASSIGNMENT = re.compile(
    r"(?i)((?:token|secret|password|passwd|api[_-]?key|bearer|authorization)[\w-]*[\"']?[=:\s]+(?:(?:bearer|basic)\s+)?)"
    r"(?:\"[^\"]*\"?|'[^']*'?|\S+)"
)
_URL_PASSWORD = re.compile(r"(://[^/\s:@]*:)[^/\s@]+(?=@)")
_LONG_TOKEN = re.compile(r"\b[A-Za-z0-9_+=-]{32,}\b")


def guard_dir(environ: Mapping[str, str]) -> Path:
    return home(environ) / "guard"


def denial_log(environ: Mapping[str, str]) -> Path:
    return guard_dir(environ) / "denials.jsonl"


def mask(text: str) -> str:
    """Hide what looks like a secret value, so logs and reports never carry one."""
    return _LONG_TOKEN.sub("***", _SECRET_ASSIGNMENT.sub(r"\1***", _URL_PASSWORD.sub(r"\1***", text)))


def short(text: str) -> str:
    return mask(text)[:SHORT]


def load_task_scope(task: str, environ: Mapping[str, str]) -> tuple[Scope, str] | None:
    """Return the scope and role the factory wrote for `task`, or `None` when it wrote none.

    Raises:
        StateError: The file exists but is not what the factory writes.
    """
    if not TASK_ID.fullmatch(task):
        return None
    path = guard_dir(environ) / "scopes" / f"{task}.json"
    data = read_json(path)
    if data is None:
        return None
    scope = data.get("scope") if isinstance(data, dict) else None
    if not isinstance(scope, dict):
        raise StateError(f"{path} needs a `scope` object; rewrite it from the factory")
    return Scope.from_mapping(scope), str(data.get("role") or "builder")


def append_records(environ: Mapping[str, str], records: list[dict[str, Any]]) -> None:
    for record in records:
        append_line(denial_log(environ), json.dumps(record, sort_keys=True))


def read_recent_records(environ: Mapping[str, str]) -> list[dict[str, Any]]:
    """Read the end of the denial log; a line cut in half by a crash is skipped."""
    path = denial_log(environ)
    try:
        with path.open("rb") as stream:
            stream.seek(0, 2)
            stream.seek(max(0, stream.tell() - _TAIL_BYTES))
            lines = stream.read().decode("utf-8", "replace").split("\n")
    except FileNotFoundError:
        return []
    return [record for record in map(_decode, lines) if record is not None]


def _decode(line: str) -> dict[str, Any] | None:
    try:
        record = json.loads(line)
    except ValueError:
        return None
    return record if isinstance(record, dict) else None
