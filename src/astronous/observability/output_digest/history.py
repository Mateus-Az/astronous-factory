"""The index of calls that were shortened or failed, and the warning for an error that comes back. Pure: no files."""

import json
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any

PREFIX = "[output_digest]"


@dataclass(frozen=True)
class Record:
    """One line of the index. Kept under 2 KB so one append is one write."""

    ts: int
    name: str
    task: str
    exit_code: int | None
    bytes_in: int
    bytes_out: int
    errors: int
    signature: str
    file: str | None

    def to_line(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False)


def parse_tail(raw: bytes) -> list[Mapping[str, Any]]:
    """Read records from the end of the index. A line cut by the start of the window or damaged is skipped.

    Lines end at a newline only: `str.splitlines` would also cut a record at a Unicode separator inside its text.
    """
    records: list[Mapping[str, Any]] = []
    for line in raw.decode("utf-8", "replace").split("\n"):
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict):
            records.append(value)
    return records


def earlier_matches(
    records: Sequence[Mapping[str, Any]], signature: str, task: str, now: int, window_minutes: int
) -> list[Mapping[str, Any]]:
    """Return the records with the same error inside the window, for the same task when the task is known."""
    if not signature:
        return []
    return [
        record
        for record in records
        if record.get("signature") == signature
        and 0 <= now - _timestamp(record) <= window_minutes * 60
        and (not task or record.get("task") == task)
    ]


def repeated_notice(matches: Sequence[Mapping[str, Any]], window_minutes: int) -> str:
    """Return the warning line for an error that came back, or an empty text when it is new."""
    if not matches:
        return ""
    last = max(matches, key=_timestamp).get("file")
    where = f" (last full output: {last})" if last else ""
    return (
        f"{PREFIX} REPEATED: this error already appeared {len(matches)} time(s) in the last {window_minutes} minutes{where}. "
        "Read that output again and change the hypothesis before trying again."
    )


def with_notice(text: str, notice: str, shortened: bool) -> str:
    """Put the notice under the header of a summary, or at the end of an output shown whole."""
    if not notice:
        return text
    if shortened:
        header, _, rest = text.partition("\n")
        return f"{header}\n{notice}\n{rest}"
    return text + ("" if text.endswith("\n") or not text else "\n") + notice + "\n"


def _timestamp(record: Mapping[str, Any]) -> int:
    value = record.get("ts", 0)
    return value if isinstance(value, int) and not isinstance(value, bool) else 0
