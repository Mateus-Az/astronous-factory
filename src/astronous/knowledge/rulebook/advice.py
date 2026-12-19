"""What a person should know about the rulebook besides its problems: names written wrong, missing permissions, better checks."""

import difflib
from collections.abc import Mapping, Sequence

from astronous.common.commands import shown
from astronous.knowledge.rulebook.model import ACTIVE, Book, Item, Rule, Scope
from astronous.knowledge.rulebook.paths import ProjectFiles, missing, warning
from astronous.knowledge.rulebook.suggest import suggest

Names = Mapping[str, Sequence[str]]
"""Field of a scope to the names the factory knows."""


def advise(book: Book, known: Names, sources: ProjectFiles | None = None) -> list[str]:
    """Return one line for each thing worth a look, in the order of the items.

    `sources` are the files of the projects a scope may name, so that a path pattern that fits none of them
    is named; None when no project is known.
    """
    return [f"{item.key}: {line}" for item in book.items for line in advise_item(item, book, known, sources)]


def advise_item(
    item: Item,
    book: Book,
    known: Names,
    sources: ProjectFiles | None = None,
) -> list[str]:
    lines = _unknown_names(item.scope, known) + _absent_paths(item, sources)
    if item.permission and not book.may_run(item):
        lines.append(f"may not run yet; read it with `show {item.name}`, then `allow {item.name}`")
    if isinstance(item, Rule) and item.check is None and item.state == ACTIVE and not item.origin:
        lines += _better_check(item)
    return lines


def _absent_paths(item: Item, sources: ProjectFiles | None) -> list[str]:
    """Name a path pattern that fits no file of the projects a scope names; no path of a request reaches it."""
    files = sources.for_scope(item.scope.project) if sources else None
    if files is None:
        return []
    return [f"the path pattern {warning(pattern)}" for pattern in missing(item.scope.path, files)]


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
    edit = shown(["edit", rule.name, f"--{found.kind.replace('_', '-')}", found.value])
    return [f"the gate can check this instead of trusting the agent: `{edit}`"]
