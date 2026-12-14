"""Finds the error lines in an output and gives an error a stable identity. Pure: text in, positions out."""

import re
from collections.abc import Sequence
from dataclasses import dataclass

from astronous.observability.output_digest.settings import Rules

_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_SIGNATURE_CHARS = 200


@dataclass(frozen=True)
class ErrorUnit:
    """One error: a single line, or a block of lines. Positions are 0-based and inclusive."""

    first: int
    last: int


def split_lines(text: str) -> list[str]:
    """Split on newlines only, so line numbers match `sed -n <n>p`; a final newline adds no empty line."""
    lines = text.split("\n")
    if lines[-1] == "":
        lines.pop()
    return lines


def clean_lines(lines: Sequence[str]) -> list[str]:
    """Drop terminal colors and turn carriage returns into spaces, so progress bars stay on one line."""
    return [_ANSI.sub("", line).replace("\r", " ") for line in lines]


def find_error_units(lines: Sequence[str], rules: Rules) -> list[ErrorUnit]:
    """Return every error in the lines, in order. A block counts as one unit."""
    units: list[ErrorUnit] = []
    index = 0
    while index < len(lines):
        block_end = _block_end(lines, index, rules)
        if block_end is not None:
            units.append(ErrorUnit(index, block_end))
            index = block_end + 1
            continue
        if _is_error_line(lines[index], rules):
            units.append(ErrorUnit(index, index))
        index += 1
    return units


def error_signature(
    lines: Sequence[str], units: Sequence[ErrorUnit], exit_code: int | None, rules: Rules
) -> str:
    """Identify an error by the first line of its first two units; two runs of the same failure give the same text.

    With no error line but a failing exit code, the last non-empty line stands in. A clean run has no signature.
    """
    chosen = [lines[unit.first] for unit in units[:2]]
    if not chosen and exit_code:
        chosen = [line for line in lines if line.strip()][-1:]
    return normalize(" | ".join(chosen), rules)


def normalize(text: str, rules: Rules) -> str:
    """Replace the configured noise by `#`, digits by `0`, collapse spaces and lower the case."""
    for pattern in rules.noise:
        text = pattern.sub("#", text)
    return re.sub(r"\s+", " ", re.sub(r"\d+", "0", text)).strip().lower()[:_SIGNATURE_CHARS]


def _is_error_line(line: str, rules: Rules) -> bool:
    if rules.benign.search(line) or not rules.error.search(line):
        return False
    return not rules.progress.match(line) or bool(rules.hard_error.search(line))


def _block_end(lines: Sequence[str], index: int, rules: Rules) -> int | None:
    for block in rules.blocks:
        if block.start.match(lines[index]):
            end = index + 1
            while end < len(lines) and lines[end][:1] in (" ", "\t"):
                end += 1
            if block.closing_line and end < len(lines):
                end += 1
            return end - 1
    return None
