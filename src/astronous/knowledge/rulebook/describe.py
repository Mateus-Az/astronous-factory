"""Words for a person: an item, its history, what an agent receives and what a check found. Pure."""

import time
import unicodedata
from dataclasses import asdict
from typing import Any

from astronous.knowledge.rulebook.enforce import Report
from astronous.knowledge.rulebook.folders import Files
from astronous.knowledge.rulebook.history import Entry
from astronous.knowledge.rulebook.model import Book, Item, Skill
from astronous.knowledge.rulebook.render import Rendering
from astronous.knowledge.rulebook.select import Selection
from astronous.knowledge.rulebook.service import main_file

_SHOWN_FINDINGS = 30
_SHOWN_LINES = 100


def item_data(item: Item) -> dict[str, Any]:
    return {"key": item.key, "kind": kind_of(item), **asdict(item)}


def kind_of(item: Item) -> str:
    if isinstance(item, Skill):
        return "skill"
    return "enforced rule" if item.check else "rule"


def first_line(item: Item) -> str:
    text = item.description if isinstance(item, Skill) else item.text
    line = text.split("\n")[0]
    return line if len(line) <= 80 else f"{line[:77]}..."


def file_texts(item: Item, files: Files) -> list[str]:
    """Return what a person has to read before allowing anything: the main file, every script and what they may load."""
    main = main_file(item.key)
    scripts = [f"{item.key}/{script}" for script in item.scripts] if isinstance(item, Skill) else []
    lines = []
    for path in (main, *scripts):
        lines += [f"--- {path}", *_visible(files[path]).rstrip("\n").split("\n")]
    for path in sorted(files.keys() - {main, *scripts}):
        shown = _visible(files[path]).rstrip("\n").split("\n")
        lines += [f"--- {path}", *shown[:_SHOWN_LINES]]
        if len(shown) > _SHOWN_LINES:
            lines.append(f"... {len(shown) - _SHOWN_LINES} more lines in the file")
    return [*lines, "---"]


def _visible(content: bytes) -> str:
    """Spell out the characters that could hide a part of the text on a terminal."""
    text = content.decode("utf-8", errors="backslashreplace")
    return "".join(
        one if one in "\n\t" or unicodedata.category(one) not in ("Cc", "Cf") else repr(one)[1:-1]
        for one in text
    )


def change_line(entry: Entry) -> str:
    return f"  {spoken_time(entry.at)} {entry.action} by {entry.who}" + (
        f": {entry.why}" if entry.why else ""
    )


def spoken_time(moment: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(moment))


def explained_text(selection: Selection, rendering: Rendering, book: Book) -> str:
    fitting = sum(placed.fits for placed in rendering.items)
    lines = [f"This agent receives {fitting} item(s), {rendering.size} of {rendering.limit} bytes:"]
    for number, placed in enumerate(rendering.items, 1):
        item, reason = placed.chosen.item, placed.chosen.reason
        left_out = "" if placed.fits else "  LEFT OUT FOR SIZE"
        lines.append(
            f"{number:3}. {item.key}  {placed.size} bytes  {kind_of(item)}, because: {reason}{left_out}"
        )
    if selection.left_out:
        lines.append("It does not receive:")
        lines += [f"   - {one.item.key}  {one.reason}" for one in selection.left_out]
    lines += [f"PROBLEM {problem}" for problem in book.problems]
    return "\n".join([*lines, "The exact text:", "", rendering.text or "(nothing)"])


def explained_data(selection: Selection, rendering: Rendering) -> dict[str, Any]:
    return {
        "text": rendering.text,
        "size": rendering.size,
        "limit": rendering.limit,
        "items": [
            {"key": one.chosen.item.key, "reason": one.chosen.reason, "size": one.size, "fits": one.fits}
            for one in rendering.items
        ],
        "left_out": [{"key": one.item.key, "reason": one.reason} for one in selection.left_out],
    }


def report_lines(report: Report, with_rule: bool) -> list[str]:
    lines = []
    for finding in report.findings[:_SHOWN_FINDINGS]:
        place = f"{finding.path}:{finding.line}" if finding.line else finding.path or "the whole change"
        lines.append(
            f"  {place}  {finding.problem}" + (f"  [{finding.rule}] {finding.text}" if with_rule else "")
        )
    hidden = len(report.findings) - _SHOWN_FINDINGS
    lines += [f"  and {hidden} more"] if hidden > 0 else []
    return [*lines, *(f"  NO ANSWER {rule}: {reason}" for rule, reason in report.unanswered.items())]


def report_data(report: Report) -> dict[str, Any]:
    return {"outcome": report.outcome, **asdict(report)}
