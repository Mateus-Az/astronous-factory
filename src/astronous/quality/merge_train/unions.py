"""Text rules for conflicts: join two sides that only added lines, and spot declarations a merge repeated."""

from collections import Counter
from collections.abc import Collection

_MARKERS = {"<" * 7: "ours", "|" * 7: "base", "=" * 7: "theirs", ">" * 7: "end"}
_NEXT_SECTION = {"": "ours", "ours": "base", "base": "theirs", "theirs": "end"}


class NotAdditiveError(Exception):
    """The conflict needs a person or the author of the branch. The message says why."""


def join_additions(text: str) -> str:
    """Resolve every `diff3` conflict whose base is empty by keeping our lines and then theirs.

    Lines that both sides start with, such as the same new heading, enter once.

    Raises:
        NotAdditiveError: A side changed existing lines, or the markers cannot be told from the content.
    """
    output: list[str] = []
    sections: dict[str, list[str]] = {}
    current = ""
    for line in text.splitlines(keepends=True):
        section = _section_of(line)
        # A line of "=======" outside a conflict is an underline in many text formats.
        if not section or (not current and section != "ours"):
            (sections[current] if current else output).append(line)
            continue
        if _NEXT_SECTION[current] != section:
            raise NotAdditiveError("conflict markers are nested or mixed with the content")
        if section == "end":
            output += _join(sections)
            current = ""
        else:
            if section == "ours":
                sections = {"ours": [], "base": [], "theirs": []}
            current = section
    if current or not sections:
        raise NotAdditiveError("the conflict has no complete markers")
    return "".join(output)


def _section_of(line: str) -> str:
    marker, rest = line[:7], line[7:].strip("\r\n")
    return _MARKERS.get(marker, "") if not rest or rest.startswith(" ") else ""


def _join(sections: dict[str, list[str]]) -> list[str]:
    if any(line.strip() for line in sections["base"]):
        raise NotAdditiveError("both sides changed lines that already existed")
    ours = sections["ours"]
    if ours and not ours[-1].endswith("\n"):
        ours[-1] += "\n"
    theirs = sections["theirs"]
    shared = next(
        (i for i, (a, b) in enumerate(zip(ours, theirs, strict=False)) if a != b), min(len(ours), len(theirs))
    )
    return ours + theirs[shared:]


def repeated_declarations(
    merged: Collection[str], ours: Collection[str], theirs: Collection[str]
) -> tuple[str, ...]:
    """Return what appears more times after the merge than on either side. Spaces do not tell them apart."""
    after, left, right = (Counter("".join(text.split()) for text in side) for side in (merged, ours, theirs))
    return tuple(
        sorted(name for name, count in after.items() if count > 1 and count > max(left[name], right[name]))
    )


def first_conflict(text: str, max_chars: int) -> str:
    """Return the text from the first conflict marker on, cut at `max_chars`."""
    start = text.find("<" * 7)
    excerpt = text[start : start + max_chars]
    return excerpt if start >= 0 else ""
