"""Builds the short text: first lines, the errors hidden in the middle, last lines. Pure: lines in, text out."""

import re
from collections.abc import Sequence
from dataclasses import dataclass

from astronous.observability.output_digest.scan import ErrorUnit
from astronous.observability.output_digest.settings import Settings


@dataclass(frozen=True)
class Summary:
    text: str
    errors_in_omitted: int
    errors_shown: int


@dataclass(frozen=True)
class _Layout:
    head: int
    tail: int
    errors: int

    def shrunk(self) -> "_Layout":
        """Give up first and last lines before giving up errors: a listed error is what the reader needs."""
        if self.head or self.tail:
            return _Layout(self.head // 2, self.tail // 2, self.errors)
        return _Layout(0, 0, self.errors // 2)

    @property
    def can_shrink(self) -> bool:
        return bool(self.head or self.tail or self.errors > 1)


def summarize(
    lines: Sequence[str],
    units: Sequence[ErrorUnit],
    header: str,
    footer: str,
    settings: Settings,
    exit_code: int | None,
) -> Summary:
    """Return a summary that fits `max(max_bytes, min_summary_bytes)`; the footer always survives.

    When the output has few lines but many bytes, every line is shown, cut to its width, and the byte limit decides.
    """
    limit = max(settings.max_bytes, settings.min_summary_bytes)
    layout = _first_layout(len(lines), settings)
    summary = _render(lines, units, header, footer, layout, settings, exit_code)
    while _size(summary.text) > limit and layout.can_shrink:
        layout = layout.shrunk()
        summary = _render(lines, units, header, footer, layout, settings, exit_code)
    if _size(summary.text) > limit:
        summary = Summary(
            _hard_cut(summary.text, footer, limit), summary.errors_in_omitted, summary.errors_shown
        )
    return summary


def format_ranges(numbers: Sequence[int], limit: int) -> str:
    """Turn `[679, 680, 681, 700]` into `L679-L681, L700`; ranges past `limit` become `+N lines`."""
    ranges: list[list[int]] = []
    for number in numbers:
        if ranges and number == ranges[-1][1] + 1:
            ranges[-1][1] = number
        else:
            ranges.append([number, number])
    shown = ", ".join(f"L{a}" if a == b else f"L{a}-L{b}" for a, b in ranges[:limit])
    hidden = sum(b - a + 1 for a, b in ranges[limit:])
    return f"{shown} +{hidden} lines" if hidden else shown


def cut_line(line: str, width: int) -> str:
    return line if len(line) <= width else f"{line[:width]}... [{len(line)} chars]"


def _size(text: str) -> int:
    return len(text.encode())


def _first_layout(total: int, settings: Settings) -> _Layout:
    if total > settings.head_lines + settings.tail_lines:
        return _Layout(settings.head_lines, settings.tail_lines, settings.max_errors)
    return _Layout(total, 0, settings.max_errors)


def _render(
    lines: Sequence[str],
    units: Sequence[ErrorUnit],
    header: str,
    footer: str,
    layout: _Layout,
    settings: Settings,
    exit_code: int | None,
) -> Summary:
    gap_start, gap_end = layout.head, len(lines) - layout.tail
    out = [header, *(cut_line(line, settings.head_width) for line in lines[: layout.head])]
    shown = total = 0
    if gap_start < gap_end:
        gap_units = [unit for unit in units if unit.last >= gap_start and unit.first < gap_end]
        gap, total, shown = _gap_lines(lines, gap_units, (gap_start, gap_end), layout.errors, settings)
        out += gap
        if exit_code and not units:
            out.append(
                "  NOTE: exit code is not 0 and no error line was recognized; check the last lines and the full output."
            )
    out += (cut_line(line, settings.head_width) for line in lines[gap_end:])
    out.append(footer)
    return Summary("\n".join(out), total, shown)


def _gap_lines(
    lines: Sequence[str],
    gap_units: Sequence[ErrorUnit],
    gap: tuple[int, int],
    budget: int,
    settings: Settings,
) -> tuple[list[str], int, int]:
    unique, repeats = _distinct(lines, gap_units)
    shown = unique[:budget]
    out = [
        f"... {gap[1] - gap[0]} lines omitted (L{gap[0] + 1}-L{gap[1]}); errors in the omitted part: {len(shown)} of {len(unique)}"
    ]
    for unit in shown:
        shown_lines = range(max(unit.first, gap[0]), min(unit.last, gap[1] - 1) + 1)
        out += [f"L{n + 1}: {cut_line(lines[n], settings.error_width)}" for n in shown_lines]
        if unit.first in repeats:
            out.append(f"  (same also at: {format_ranges(repeats[unit.first], 30)})")
    if len(unique) > budget:
        out.append(
            "  (only in the full output: "
            + format_ranges([unit.first + 1 for unit in unique[budget:]], 40)
            + ")"
        )
    return out, len(unique), len(shown)


def _distinct(
    lines: Sequence[str], units: Sequence[ErrorUnit]
) -> tuple[list[ErrorUnit], dict[int, list[int]]]:
    """Keep the first of each repeated error. A single line repeats when only its digits differ; a block, when identical."""
    first_seen: dict[str, int] = {}
    unique: list[ErrorUnit] = []
    repeats: dict[int, list[int]] = {}
    for unit in units:
        key = "\n".join(lines[unit.first : unit.last + 1])
        if unit.first == unit.last:
            key = re.sub(r"\d+", "#", key)
        if key in first_seen:
            repeats.setdefault(first_seen[key], []).append(unit.first + 1)
        else:
            first_seen[key] = unit.first
            unique.append(unit)
    return unique, repeats


def _hard_cut(text: str, footer: str, limit: int) -> str:
    note = f"\n... [cut at the {limit} byte limit]\n"
    room = max(limit - _size(footer) - _size(note), 0)
    return text.encode()[:room].decode("utf-8", "ignore") + note + footer
