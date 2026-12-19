"""What a person does with the rulebook: each use case reads it, builds the new text and changes it under the lock."""

import re
import unicodedata
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass, replace
from pathlib import Path

from astronous.knowledge.rulebook.document import DocumentError, plain_lines, read_document, set_fields
from astronous.knowledge.rulebook.enforce import PROJECT_FOLDER
from astronous.knowledge.rulebook.folders import SKILL_FILE, Files, read_import, read_rulebook
from astronous.knowledge.rulebook.history import Author, Entry
from astronous.knowledge.rulebook.library import Rulebook, Transaction
from astronous.knowledge.rulebook.loader import read_item
from astronous.knowledge.rulebook.model import (
    ACTIVE,
    CHECK_KINDS,
    DRAFT,
    Book,
    Item,
    Problem,
    Rule,
    RulebookError,
    Skill,
)
from astronous.knowledge.rulebook.parse import check_name
from astronous.knowledge.rulebook.system import is_link

Fields = Mapping[str, str | list[str] | None]
_NAME_WORDS = 5
_SMALL_WORDS = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "every",
        "for",
        "from",
        "in",
        "is",
        "it",
        "of",
        "on",
        "or",
        "that",
        "the",
        "this",
        "to",
        "with",
        "your",
    ]
)


@dataclass(frozen=True)
class Imported:
    added: tuple[str, ...]
    unchanged: tuple[str, ...]


def add_rule(rulebook: Rulebook, text: str, fields: Fields, name: str, author: Author) -> str:
    """Write a new rule and return its key. A command given here is allowed: the person just wrote it.

    Raises:
        RulebookError: The name is taken, or the rule is not valid.
    """
    with rulebook.transaction("add", author) as change:
        key = f"rules/{name}" if name else _free_key(change, text)
        if name and (reason := check_name(name)):
            raise RulebookError(reason)
        if change.has(key):
            raise RulebookError(f"{key} exists already; use `edit {name}`, or choose another name")
        change.write(key, {f"{key}.md": _new_text(text, fields)})
        if fields.get("command"):
            change.allow(key)
    return key


def propose_rule(rulebook: Rulebook, text: str, fields: Fields, source: str, author: Author) -> str | None:
    """Write a draft for a person to judge, and return its key.

    Args:
        source: What the draft comes from, such as `lesson/disk-full`. The same source never proposes twice, so a
            draft that a person refused does not come back.
    """
    if not source:
        raise RulebookError("a proposal needs a source, such as `lesson/disk-full`")
    with rulebook.transaction("propose", author, source) as change:
        if any(entry.source == source for entry in change.entries):
            return None
        key = _free_key(change, text)
        change.write(key, {f"{key}.md": _new_text(text, {**fields, "state": DRAFT})})
    return key


def import_items(rulebook: Rulebook, source: Path, overwrite: bool, author: Author) -> Imported:
    """Copy rules and skills into the rulebook: all of them, or none when one has a problem. Nothing is run.

    Raises:
        RulebookError: Nothing was found, a file is not valid, or an item exists with another content.
    """
    found = read_import(source)
    problems = [*found.broken.values(), *found.ignored]
    if problems:
        raise RulebookError(*problems)
    if not found.items:
        raise RulebookError(f"{source} has no rule (*.md) and no skill (a folder with {SKILL_FILE})")
    added: list[str] = []
    unchanged: list[str] = []
    with rulebook.transaction("import", author) as change:
        for key, files in found.items.items():
            same = change.holds(key, files)
            if change.has(key) and not same and not overwrite:
                problems.append(
                    Problem(key, "exists with another content; add --replace to take the new one")
                )
            (unchanged if same else added).append(key)
            if not same:
                change.write(key, files)
        if problems:
            raise RulebookError(*problems)
    return Imported(tuple(added), tuple(unchanged))


def set_state(rulebook: Rulebook, name: str, state: str, author: Author) -> Item:
    """Turn a rule or a skill on or off.

    Raises:
        RulebookError: It would run a command nobody allowed, or it conflicts with an active rule.
    """
    with rulebook.transaction("on" if state == ACTIVE else state, author) as change:
        item = change.book.find(name)
        if state == ACTIVE and isinstance(item, Rule) and item.permission and not change.book.may_run(item):
            raise RulebookError(
                f"{item.key} runs `{item.check}`; read it, then `allow {item.name}`, then `on`"
            )
        _rewrite(change, item, {"state": state}, None)
    return replace(item, state=state)


def edit_fields(rulebook: Rulebook, name: str, fields: Fields, text: str | None, author: Author) -> str:
    """Change some fields or the text of an item and return its key. A new check replaces the old one."""
    with rulebook.transaction("edit", author) as change:
        item = change.book.find(name)
        changes = dict(fields)
        if any(kind in fields for kind in CHECK_KINDS):
            changes = {**dict.fromkeys(CHECK_KINDS), "timeout": None, **changes}
        _rewrite(change, item, changes, text)
        if fields.get("command"):
            change.allow(item.key)
    return item.key


def replace_text(rulebook: Rulebook, key: str, before: Files, after: Files, author: Author) -> None:
    """Take the text a person wrote in an editor.

    Raises:
        RulebookError: Somebody else changed the item meanwhile, or the new text is not valid.
    """
    with rulebook.transaction("edit", author) as change:
        if read_rulebook(rulebook.folder).items.get(key) != before:
            raise RulebookError(f"{key} changed while you were editing it; look at it and edit again")
        change.write(key, after)


def allow(rulebook: Rulebook, item: Item, author: Author) -> None:
    """Let exactly this content run: the command of a rule, or the scripts of a skill."""
    if not item.permission:
        raise RulebookError(f"{item.key} has nothing to run")
    with rulebook.transaction("allow", author) as change:
        change.permissions[item.key] = item.permission


def undo(rulebook: Rulebook, name: str, author: Author) -> tuple[Entry, list[Path]]:
    """Take back the newest change, of one item or of any.

    Returns:
        The change, and where a text went that was on disk but never in use.
    """
    with rulebook.transaction("undo", author) as change:
        entry = change.undo(name)
    return entry, change.kept


def with_project_rules(rulebook: Rulebook, book: Book, project: str, folder: Path, is_trusted: bool) -> Book:
    """Add the rules and skills a project carries in `.astronous/`, if the person trusts the project with that.

    They hold for that project only, never replace a rule of the person, and their commands need a permission too.
    """
    root = folder / PROJECT_FOLDER
    if is_link(root) or not root.is_dir():
        return replace(book, project_has_rules=is_trusted)
    found = read_rulebook(root)
    if not is_trusted:
        if not found.items and not found.broken:
            return book
        advice = f"ignored: add {project} to `trusted_projects` to let its files make rules"
        return replace(book, problems=(*book.problems, Problem(f"{project}/{PROJECT_FOLDER}", advice)))
    items, problems = [], [*found.broken.values(), *found.ignored]
    for key, files in found.items.items():
        try:
            rulebook.loader.refuse_unsafe(read_item(key, files), files)
            items.append(read_item(key, files, project))
        except RulebookError as error:
            problems += error.problems
    return Book(
        rules=(*book.rules, *(item for item in items if isinstance(item, Rule))),
        skills=(*book.skills, *(item for item in items if isinstance(item, Skill))),
        allowed=book.allowed,
        project_has_rules=True,
        problems=(
            *book.problems,
            *(replace(one, place=f"{project}/{PROJECT_FOLDER}/{one.place}") for one in problems),
        ),
    )


def main_file(key: str) -> str:
    """Return the path of the file a person edits."""
    return f"{key}/{SKILL_FILE}" if key.startswith("skills/") else f"{key}.md"


def _rewrite(change: Transaction, item: Item, fields: Fields, text: str | None) -> None:
    files = change.files(item)
    path = main_file(item.key)
    written = plain_lines(files[path].decode("utf-8"))
    if text is not None:
        body = read_document(written).body
        written = written[: written.rindex(body)] + text.strip() + "\n"
    change.write(item.key, {**files, path: set_fields(written, fields).encode()})


def _new_text(text: str, fields: Fields) -> bytes:
    if not text.strip():
        raise RulebookError("the rule has no text; write one sentence that says what the agent should do")
    with suppress(DocumentError):
        if read_document(text).fields:
            raise RulebookError("write the sentence only; use the options for its scope and its check")
    return set_fields(text.strip() + "\n", fields).encode()


def _free_key(change: Transaction, text: str) -> str:
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    words = [word for word in re.findall(r"[a-z0-9]+", plain) if word not in _SMALL_WORDS]
    stem = "rules/" + ("-".join(words[:_NAME_WORDS])[:50].strip("-") or "rule")
    key, number = stem, 2
    while change.has(key):
        key, number = f"{stem}-{number}", number + 1
    return key
