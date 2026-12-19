"""Reads usage and quota readings from line-delimited JSON logs, as the configuration describes them.

It knows no provider: where each value sits in a line comes from configuration. It only reads, and it
never calls a model or the network.
"""

import json
import math
import re
import stat
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from astronous.common.errors import ConfigError, StateError
from astronous.routing.usage.model import UNTRACKED, Call, Reading, Tokens

_Needles = tuple[tuple[tuple[str, ...], ...], ...]

TOKEN_FIELDS = ("input", "output", "cache_write", "cache_read", "reasoning")
_MIN_EPOCH = 1e9
"""Smaller timestamps are the 1970 placeholder some tools write for "no date"."""


@dataclass(frozen=True)
class ContextRule:
    """Lines that carry no usage but set values (model, effort, directory) for the lines after them."""

    where: Mapping[str, Any]
    fields: Mapping[str, str]


@dataclass(frozen=True)
class RecordRule:
    where: Mapping[str, Any]
    time: str | None
    """Path of the timestamp; None when lines carry none, and the file's modification time is used."""
    fields: Mapping[str, str]
    id: str | None
    """Lines with the same id are one response written several times; the last one wins."""
    cumulative: bool
    """The token fields are running totals of the file; the call is the difference."""
    input_includes_cache: bool
    """The provider counts cached tokens inside `input`; subtract them."""


@dataclass(frozen=True)
class WindowRule:
    name: str
    used_pct: str
    resets_at: str | None
    when: Mapping[str, Any]
    """Extra conditions on the line, to name a window by its length rather than by its position."""


@dataclass(frozen=True)
class QuotaRule:
    where: Mapping[str, Any]
    time: str | None
    windows: tuple[WindowRule, ...]


@dataclass(frozen=True)
class SourceSpec:
    provider: str
    root: str
    glob: str
    account_pattern: re.Pattern[str] | None
    """Applied to the file path below `root`; group 1 is the account."""
    default_account: str
    task_field: str | None
    task_pattern: re.Pattern[str] | None
    context: tuple[ContextRule, ...]
    records: RecordRule | None
    quota: QuotaRule | None


def epoch(value: Any) -> float | None:
    """Return seconds since the epoch from a number or an ISO 8601 text; None when there is no real date."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        seconds = _finite(value)
    elif isinstance(value, str) and value:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        seconds = (parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)).timestamp()
    else:
        return None
    return seconds if seconds is not None and seconds > _MIN_EPOCH else None


def _finite(value: int | float) -> float | None:
    """Return the number as a float, or None when it is NaN, infinite or too large for a float."""
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def lookup(document: Mapping[str, Any], path: str) -> Any:
    """Return the value at a dotted path, or None when any step is missing."""
    value: Any = document
    for part in path.split("."):
        if not isinstance(value, Mapping):
            return None
        value = value.get(part)
    return value


def read_source(spec: SourceSpec, since: float) -> tuple[list[Call], list[Reading]]:
    """Read every file of a source that changed since `since`, and return the calls and readings after it."""
    root = Path(spec.root).expanduser()
    real_root = root.resolve()
    by_id: dict[tuple[str, str], Call] = {}
    anonymous: list[Call] = []
    readings: list[Reading] = []
    needles = _needles(spec)
    for path in sorted(root.glob(spec.glob)):
        if not path.resolve().is_relative_to(real_root):
            continue
        modified = _modified(path)
        if modified is None or modified < since:
            continue
        relative = path.relative_to(root).as_posix()
        scanner = _Scanner(spec, _account(spec, relative), f"{spec.provider}/{relative}", modified)
        _scan(path, scanner, needles)
        for call_id, call in scanner.calls:
            if call_id is None:
                anonymous.append(call)
            else:
                by_id[call.account, call_id] = call
        readings += scanner.readings
    calls = [call for call in (*by_id.values(), *anonymous) if call.at >= since]
    return calls, [reading for reading in readings if reading.read_at >= since]


def _modified(path: Path) -> float | None:
    """Return the modification time of a regular file; None for anything else, or a file rotated away meanwhile."""
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    return info.st_mtime if stat.S_ISREG(info.st_mode) else None


def parse_sources(raw: Sequence[Mapping[str, Any]]) -> tuple[SourceSpec, ...]:
    """Raises:
    ConfigError: a source lacks a required key or has a pattern that does not compile.
    """
    return tuple(_parse_source(index, entry) for index, entry in enumerate(raw))


class _Scanner:
    """State of one file: values remembered from context lines, and the running totals."""

    def __init__(self, spec: SourceSpec, account: str, origin: str, modified: float) -> None:
        self.spec, self.account, self.origin, self._modified = spec, account, origin, modified
        self.calls: list[tuple[str | None, Call]] = []
        self.readings: list[Reading] = []
        self._remembered: dict[str, Any] = {}
        self._previous: dict[str, int] | None = None

    def feed(self, document: dict[str, Any]) -> None:
        for rule in self.spec.context:
            if _matches(rule.where, document):
                self._remembered.update(_resolve(rule.fields, document))
        if self.spec.records and _matches(self.spec.records.where, document):
            self._record(self.spec.records, document)
        if self.spec.quota and _matches(self.spec.quota.where, document):
            self._quota(self.spec.quota, document)

    def _record(self, rule: RecordRule, document: dict[str, Any]) -> None:
        at = self._moment(rule.time, document)
        if at is None:
            return
        values = {**self._remembered, **_resolve(rule.fields, document)}
        counts = {name: _count(values.get(name)) for name in TOKEN_FIELDS}
        if rule.cumulative:
            counts = self._difference(counts)
            if not any(counts.values()):
                return
        if rule.input_includes_cache:
            counts["input"] = max(0, counts["input"] - counts["cache_read"])
        effort = values.get("effort")
        call = Call(
            provider=self.spec.provider,
            account=self.account,
            task=_task(self.spec, values),
            model=str(values.get("model") or "unknown"),
            effort=str(effort) if effort else None,
            at=at,
            tokens=Tokens(**counts),
            origin=self.origin,
        )
        call_id = lookup(document, rule.id) if rule.id else None
        self.calls.append((None if call_id is None else str(call_id), call))

    def _moment(self, path: str | None, document: dict[str, Any]) -> float | None:
        return epoch(lookup(document, path)) if path else self._modified

    def _difference(self, counts: dict[str, int]) -> dict[str, int]:
        previous = self._previous
        if previous is None or sum(counts.values()) < sum(previous.values()):
            previous = dict.fromkeys(counts, 0)  # a restarted session counts from zero again
        self._previous = counts
        return {name: max(0, counts[name] - previous[name]) for name in counts}

    def _quota(self, rule: QuotaRule, document: dict[str, Any]) -> None:
        at = self._moment(rule.time, document)
        if at is None:
            return
        for window in rule.windows:
            if not _matches(window.when, document):
                continue
            used = lookup(document, window.used_pct)
            used = None if isinstance(used, bool) or not isinstance(used, int | float) else _finite(used)
            if used is None:
                continue
            resets = epoch(lookup(document, window.resets_at)) if window.resets_at else None
            self.readings.append(
                Reading(at, self.spec.provider, self.account, window.name, used, resets, "log")
            )


def _scan(path: Path, scanner: _Scanner, needles: _Needles | None) -> None:
    try:
        for document in _documents(path, needles):
            scanner.feed(document)
    except OSError as error:
        raise StateError(
            f"cannot read {path}: {error.strerror}; fix its permissions or leave it out of the source glob"
        ) from error


def _documents(path: Path, needles: _Needles | None) -> Iterator[dict[str, Any]]:
    with path.open(encoding="utf-8", errors="replace") as stream:
        for line in stream:
            if not line.endswith("\n"):
                continue  # the last line may be half written while the agent is still running
            if needles is not None and not any(_has_all(line, group) for group in needles):
                continue
            try:
                document = json.loads(line)
            except ValueError:
                continue  # one damaged line must not hide the rest of a log we do not own
            if isinstance(document, dict):
                yield document


def _needles(spec: SourceSpec) -> _Needles | None:
    """Texts a line must contain to be worth parsing; None when some rule accepts any line.

    A text may sit in the line as written or escaped, so both forms count: a log written with ASCII escapes
    holds `\\u00e9` where the filter says `é`.
    """
    rules = [rule.where for rule in spec.context]
    rules += [rule.where for rule in (spec.records, spec.quota) if rule]
    groups = tuple(tuple(_forms(v) for v in where.values() if isinstance(v, str)) for where in rules)
    return None if any(not group for group in groups) else groups


def _forms(text: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys((json.dumps(text, ensure_ascii=False)[1:-1], json.dumps(text)[1:-1])))


def _has_all(line: str, group: tuple[tuple[str, ...], ...]) -> bool:
    return all(any(form in line for form in forms) for forms in group)


def _matches(where: Mapping[str, Any], document: Mapping[str, Any]) -> bool:
    return all(lookup(document, path) == expected for path, expected in where.items())


def _resolve(fields: Mapping[str, str], document: Mapping[str, Any]) -> dict[str, Any]:
    found = {name: lookup(document, path) for name, path in fields.items()}
    return {name: value for name, value in found.items() if value is not None}


def _count(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return 0
    if isinstance(value, float) and not math.isfinite(value):
        return 0
    return max(0, int(value))


def _account(spec: SourceSpec, relative: str) -> str:
    found = spec.account_pattern.search(relative) if spec.account_pattern else None
    return found.group(1) if found else spec.default_account


def _task(spec: SourceSpec, values: Mapping[str, Any]) -> str:
    text = values.get(spec.task_field) if spec.task_field else None
    if not spec.task_pattern or not isinstance(text, str):
        return UNTRACKED
    found = spec.task_pattern.search(text.replace("\\", "/"))
    if not found:
        return UNTRACKED
    return found.group(1) if found.re.groups else found.group(0)


def _parse_source(index: int, entry: Mapping[str, Any]) -> SourceSpec:
    where = f"sources[{index}]"
    task = entry.get("task") or {}
    account = entry.get("account") or {}
    return SourceSpec(
        provider=_required(entry, "provider", where),
        root=_required(entry, "root", where),
        glob=entry.get("glob", "**/*.jsonl"),
        account_pattern=_pattern(account.get("pattern"), f"{where}.account.pattern"),
        default_account=account.get("default", "default"),
        task_field=task.get("field"),
        task_pattern=_pattern(task.get("pattern"), f"{where}.task.pattern"),
        context=tuple(
            ContextRule(rule.get("where") or {}, _required(rule, "fields", f"{where}.context"))
            for rule in entry.get("context") or []
        ),
        records=_parse_records(entry.get("records"), where),
        quota=_parse_quota(entry.get("quota"), where),
    )


def _parse_records(raw: Mapping[str, Any] | None, where: str) -> RecordRule | None:
    if raw is None:
        return None
    return RecordRule(
        where=raw.get("where") or {},
        time=raw.get("time"),
        fields=_required(raw, "fields", f"{where}.records"),
        id=raw.get("id"),
        cumulative=bool(raw.get("cumulative", False)),
        input_includes_cache=bool(raw.get("input_includes_cache", False)),
    )


def _parse_quota(raw: Mapping[str, Any] | None, where: str) -> QuotaRule | None:
    if raw is None:
        return None
    windows = tuple(
        WindowRule(
            _required(item, "name", f"{where}.quota.windows"),
            _required(item, "used_pct", f"{where}.quota.windows"),
            item.get("resets_at"),
            item.get("when") or {},
        )
        for item in _required(raw, "windows", f"{where}.quota")
    )
    return QuotaRule(raw.get("where") or {}, raw.get("time"), windows)


def _required(entry: Mapping[str, Any], key: str, where: str) -> Any:
    if entry.get(key) is None:
        raise ConfigError(f"{where} needs `{key}`; add it to the usage configuration (quote `~` in YAML)")
    return entry[key]


def _pattern(text: str | None, where: str) -> re.Pattern[str] | None:
    if text is None:
        return None
    try:
        return re.compile(text)
    except re.error as error:
        raise ConfigError(f"{where} is not a valid regular expression: {error}") from error
