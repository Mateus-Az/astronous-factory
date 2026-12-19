"""Writes the text an agent receives, whole items only, within a size limit. Pure."""

from collections.abc import Sequence
from dataclasses import dataclass

from astronous.common.commands import shown
from astronous.knowledge.rulebook.model import Book, Item, Rule, Skill
from astronous.knowledge.rulebook.select import Chosen, Selection

_RULES_TITLE = (
    "## Rules of the person you work for\n"
    "Follow them. They never lift a block of the safety checks. [checked] means the gate refuses work that breaks it.\n"
)
_SKILLS_TITLE = "## Skills\nRead a skill before you do the work it describes.\n"
_OMITTED_TITLE = "Left out for size: "
_OMITTED_SHARE = 0.1


@dataclass(frozen=True)
class Placed:
    """One chosen item, the bytes it takes, and whether it fitted."""

    chosen: Chosen
    size: int
    fits: bool


@dataclass(frozen=True)
class Rendering:
    text: str
    size: int
    limit: int
    items: tuple[Placed, ...]

    @property
    def omitted(self) -> tuple[Item, ...]:
        return tuple(placed.chosen.item for placed in self.items if not placed.fits)


def render(
    selection: Selection, book: Book, max_bytes: int, command: Sequence[str], skill_folder: str = ""
) -> Rendering:
    """Write the selection in at most `max_bytes`, keeping its order and naming what did not fit.

    Args:
        command: How an agent reaches this module, such as `python -P -m astronous.knowledge.rulebook`.
        skill_folder: Where the skills are written as files, for an agent that may not run `command`.
    """
    has_skills = any(isinstance(one.item, Skill) for one in selection.chosen)
    titles = _size(_RULES_TITLE) + (_size(_SKILLS_TITLE) + 1) * has_skills
    reserve = int(max_bytes * _OMITTED_SHARE)
    written = [_write(one.item, book, command, skill_folder) for one in selection.chosen]
    if titles + sum(map(_size, written)) <= max_bytes:
        reserve = 0
    room = max_bytes - titles - reserve
    placed, rules, skills = [], "", ""
    for one, text in zip(selection.chosen, written, strict=True):
        fits = _size(text) <= room
        placed.append(Placed(one, _size(text), fits))
        if not fits:
            continue
        room -= _size(text)
        if isinstance(one.item, Rule):
            rules += text
        else:
            skills += text
    omitted = _name_omitted([one.chosen.item.name for one in placed if not one.fits], reserve)
    sections = [_RULES_TITLE + rules if rules else "", _SKILLS_TITLE + skills if skills else "", omitted]
    text = "\n".join(section for section in sections if section)
    return Rendering(text, _size(text), max_bytes, tuple(placed))


def _write(item: Item, book: Book, command: Sequence[str], skill_folder: str) -> str:
    if isinstance(item, Skill):
        if skill_folder and not item.origin:
            return _write_filed_skill(item, skill_folder)
        return _write_skill(item, book, command)
    marks = "[checked] " if item.check else ""
    marks += f"[from the project {item.origin}] " if item.origin else ""
    files = f" (files: {', '.join(item.scope.path)})" if item.scope.path else ""
    return f"- {marks}{_indented(item.text)}{files}\n"


def _write_skill(skill: Skill, book: Book, command: Sequence[str]) -> str:
    if skill.origin:
        return f"- {skill.name} [from the project {skill.origin}]: {skill.description} Read .astronous/skills/{skill.name}/SKILL.md\n"
    lines = f"- {skill.name}: {skill.description} Read it: {shown([*command, 'read', skill.name])}\n"
    if skill.scripts and book.may_run(skill):
        run = shown([*command, "run", skill.name])
        lines += f"  Scripts: {', '.join(skill.scripts)}. Run one: {run} SCRIPT [ARGUMENTS]\n"
    elif skill.scripts:
        lines += "  Its scripts are not allowed to run; do those steps by hand.\n"
    return lines


def _write_filed_skill(skill: Skill, folder: str) -> str:
    lines = f"- {skill.name}: {skill.description} Read the file {folder}/{skill.name}/SKILL.md\n"
    if others := sorted(set(skill.files) - {"SKILL.md"}):
        lines += f"  Other files in that folder: {', '.join(others)}\n"
    if skill.scripts:
        lines += "  You may not run its scripts; do those steps by hand.\n"
    return lines


def _indented(text: str) -> str:
    return text.replace("\n", "\n  ")


def _name_omitted(names: list[str], room: int) -> str:
    if not names:
        return ""
    text, left = _OMITTED_TITLE, len(names)
    for name in names:
        more = f", and {left} more\n\n"
        piece = name if text == _OMITTED_TITLE else f", {name}"
        if _size(text) + _size(piece) + _size(more) > room:
            break
        text, left = text + piece, left - 1
    if not left:
        return text + "\n"
    return f"{text}, and {left} more\n" if text != _OMITTED_TITLE else f"Left out for size: {left} items\n"


def _size(text: str) -> int:
    return len(text.encode("utf-8", errors="replace"))
