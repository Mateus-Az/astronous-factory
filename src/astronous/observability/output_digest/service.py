"""Decides what to show for an output, and writes the full text and the index. It runs nothing and reads no flags."""

import os
import time
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path

from astronous.common.clock import Clock, system_clock
from astronous.common.paths import home
from astronous.observability.output_digest import history, store
from astronous.observability.output_digest.model import Digest, Request
from astronous.observability.output_digest.scan import (
    ErrorUnit,
    clean_lines,
    error_signature,
    find_error_units,
    split_lines,
)
from astronous.observability.output_digest.settings import Settings
from astronous.observability.output_digest.summary import summarize

SWITCH_VARIABLE = "ASTRONOUS_OUTPUT_DIGEST"
TASK_VARIABLE = "ASTRONOUS_TASK"
INDEX_NAME = "index.jsonl"


@dataclass(frozen=True)
class Runtime:
    """What the decision may not read for itself: the environment, the time and the process id."""

    environ: Mapping[str, str] = field(default_factory=lambda: os.environ)
    clock: Clock = system_clock
    pid: int = field(default_factory=os.getpid)


@dataclass(frozen=True)
class _Output:
    raw: bytes
    lines: list[str]
    units: list[ErrorUnit]
    fits: bool


@dataclass(frozen=True)
class _Call:
    request: Request
    settings: Settings
    runtime: Runtime

    @property
    def log_root(self) -> Path:
        return (
            self.request.log_dir
            or self.settings.log_dir
            or home(self.runtime.environ) / "logs" / "output_digest"
        )


def digest(data: bytes | str, request: Request, settings: Settings, runtime: Runtime | None = None) -> Digest:
    """Return the text to show for `data`.

    Output within both limits comes back untouched. A longer one is saved whole and replaced by a summary that keeps
    the first and last lines and lists every error found in between. Failing or shortened calls are noted in the
    index, and an error that came back recently is flagged. Nothing is written when the module is switched off or
    `request.raw` is set. If the full text cannot be saved, it is shown whole with a warning: nothing is hidden.
    """
    call = _Call(request, settings, runtime or Runtime())
    raw = data if isinstance(data, bytes) else data.encode("utf-8", "replace")
    lines = split_lines(raw.decode("utf-8", "replace"))
    whole = Digest(raw.decode("utf-8", "replace"), False, request.exit_code, len(lines), len(raw))
    fits = len(raw) <= settings.max_bytes and len(lines) <= settings.max_lines
    if request.raw or _switched_off(call):
        return whole
    if fits and not request.exit_code and request.log_file is None:
        return whole
    cleaned = clean_lines(lines)
    output = _Output(raw, cleaned, find_error_units(cleaned, settings.rules), fits)
    return _note_in_index(_save_and_shorten(whole, output, call), output, call)


def _switched_off(call: _Call) -> bool:
    return call.runtime.environ.get(SWITCH_VARIABLE, "").lower() in call.settings.off_values


def _save_and_shorten(whole: Digest, output: _Output, call: _Call) -> Digest:
    if output.fits and call.request.log_file is None:
        return whole
    try:
        path = _save(output.raw, call)
    except OSError as error:
        return replace(whole, warnings=(f"could not save the full output ({error}); it is shown whole",))
    saved = replace(whole, log_path=path)
    if output.fits:
        return saved
    footer = _footer(path)
    summary = summarize(
        output.lines, output.units, _header(saved), footer, call.settings, call.request.exit_code
    )
    return replace(
        saved,
        text=summary.text,
        shortened=True,
        errors_in_omitted=summary.errors_in_omitted,
        errors_shown=summary.errors_shown,
    )


def _save(raw: bytes, call: _Call) -> Path:
    request, settings = call.request, call.settings
    if request.log_file is not None:
        return store.write_replacing(request.log_file, raw)
    scope = store.safe_name(request.scope, "general", settings.name_max_chars)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime(call.runtime.clock()))
    filename = f"{stamp}-{_label(call)}-{call.runtime.pid}.log"
    return store.write_unique(call.log_root / scope, filename, raw)


def _label(call: _Call) -> str:
    return store.safe_name(call.request.label, "cmd", call.settings.name_max_chars)


def _footer(path: Path) -> str:
    return f"{history.PREFIX} full output: {path}"


def _header(saved: Digest) -> str:
    code = f"exit={saved.exit_code} | " if saved.exit_code is not None else ""
    return f"{history.PREFIX} {code}{saved.total_lines} lines | {saved.total_bytes / 1024:.1f} KB | full output: {saved.log_path}"


def _note_in_index(result: Digest, output: _Output, call: _Call) -> Digest:
    """Append one record for a shortened or failing call, and flag an error that came back inside the window."""
    request, settings = call.request, call.settings
    if not (result.shortened or request.exit_code):
        return result
    now = int(call.runtime.clock())
    task = store.safe_name(
        call.runtime.environ.get(TASK_VARIABLE) or request.scope, "", settings.name_max_chars
    )
    signature = error_signature(output.lines, output.units, request.exit_code, settings.rules)
    index = call.log_root / INDEX_NAME
    noted = result
    try:
        recent = history.parse_tail(store.read_tail(index, settings.index_tail_bytes))
        matches = history.earlier_matches(recent, signature, task, now, settings.repeat_window_minutes)
        notice = history.repeated_notice(matches, settings.repeat_window_minutes)
        noted = replace(
            result,
            text=_text_with_notice(result, output, call, notice),
            earlier_occurrences=len(matches),
        )
        store.append_record(index, _record(noted, output, (now, task, signature), call).to_line())
    except OSError as error:
        return replace(noted, warnings=(*noted.warnings, f"could not update the index ({error})"))
    return noted


def _text_with_notice(result: Digest, output: _Output, call: _Call, notice: str) -> str:
    """A shortened summary is made again with the notice in its header, so the notice never breaks the byte limit."""
    if not (notice and result.shortened and result.log_path):
        return history.with_notice(result.text, notice, result.shortened)
    header = f"{_header(result)}\n{notice}"
    summary = summarize(
        output.lines, output.units, header, _footer(result.log_path), call.settings, call.request.exit_code
    )
    return summary.text


def _record(noted: Digest, output: _Output, identity: tuple[int, str, str], call: _Call) -> history.Record:
    now, task, signature = identity
    path = str(noted.log_path) if noted.log_path else None
    return history.Record(
        now,
        _label(call),
        task,
        noted.exit_code,
        noted.total_bytes,
        len(noted.text.encode()),
        len(output.units),
        signature,
        path,
    )
