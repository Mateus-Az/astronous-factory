"""What a person should know about the rulebook besides its problems: names written wrong, missing permissions, better checks."""

import difflib
import shlex
from collections.abc import Mapping, Sequence

from astronous.knowledge.rulebook.globs import matches
from astronous.knowledge.rulebook.model import ACTIVE, Book, Item, Rule, Scope
from astronous.knowledge.rulebook.suggest import suggest

Names = Mapping[str, Sequence[str]]
"""Field of a scope to the names the factory knows."""


def advise(
    book: Book,
    known: Names,
    files: Sequence[str] | None = None,
    project: str | None = None,
) -> list[str]:
    """Return one line for each thing worth a look, in the order of the items.

    `files` are the files of a project, so that a path pattern that fits none of them is named;
    None when no project folder is known.
    """
    return [
        f"{item.key}: {line}"
        for item in book.items
        for line in advise_item(item, book, known, files, project)
    ]


def advise_item(
    item: Item,
    book: Book,
    known: Names,
    files: Sequence[str] | None = None,
    project: str | None = None,
) -> list[str]:
    lines = _unknown_names(item.scope, known) + _absent_paths(item, files, project)
    if item.permission and not book.may_run(item):
        lines.append(f"may not run yet; read it with `show {item.name}`, then `allow {item.name}`")
    if isinstance(item, Rule) and item.check is None and item.state == ACTIVE and not item.origin:
        lines += _better_check(item)
    return lines


def _absent_paths(item: Item, files: Sequence[str] | None, project: str | None) -> list[str]:
    """Name a path pattern that fits no file of a project this machine has; no path of a request reaches it."""
    if files is None or (item.scope.project and project not in item.scope.project):
        return []
    return [
        f"the path pattern {pattern!r} matches no file of the project; check where it starts"
        for pattern in item.scope.path
        if not any(matches(pattern, path) for path in files)
    ]


def _unknown_names(scope: Scope, known: Names) -> list[str]:
    lines = []
    for field, values in scope.named():
        for value in values if known.get(field) else ():
            if value not in known[field]:
                near = difflib.get_close_matches(value, known[field], 1)
                hint = f"did you mean {near[0]}?" if near else f"known: {', '.join(known[field])}"
                lines.append(f"the factory knows no {field} {value!r}, so nobody receives this; {hint}")
    return lines


def _better_check(rule: Rule) -> list[str]:
    found = suggest(rule.text)
    if found is None:
        return []
    option = f"--{found.kind.replace('_', '-')} {shlex.quote(found.value)}"
    return [f"the gate can check this instead of trusting the agent: `edit {rule.name} {option}`"]
