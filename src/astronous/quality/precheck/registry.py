"""Names that must be declared once across many files, and match a reference list.

Why: two branches that each add the same name merge without a conflict and break the build minutes later.
A problem that the change did not touch is reported as inherited, so an old defect never blames a new branch.
"""

import re
from collections import Counter
from dataclasses import dataclass

from astronous.quality.precheck.config import Registry
from astronous.quality.precheck.context import Context
from astronous.quality.precheck.globs import select
from astronous.quality.precheck.model import Check, Item, rejecting, warning
from astronous.quality.precheck.text import lines_at, mentions, strip_comments

_WORD = re.compile(r"\w+")


@dataclass(frozen=True)
class Declaration:
    name: str
    path: str
    line: int


def declarations_in(path: str, text: str, registry: Registry) -> list[Declaration]:
    """Find every declared name in one file, ignoring commented-out declarations."""
    clean = strip_comments(text)
    matches = list(registry.declaration.finditer(clean))
    lines = lines_at(clean, (match.start() for match in matches))
    return [Declaration(match[1], path, line) for match, line in zip(matches, lines, strict=True)]


def repeated_declarations(found: list[Declaration]) -> list[Item]:
    """Report each declaration after the first of the same name, pointing at the first."""
    first: dict[str, Declaration] = {}
    items: list[Item] = []
    for declaration in found:
        earlier = first.setdefault(declaration.name, declaration)
        if earlier is not declaration:
            detail = f"{declaration.name} is already declared at {earlier.path}:{earlier.line}; keep one declaration"
            items.append(Item(declaration.path, detail, declaration.line, declaration.name))
    return items


def reference_names(text: str, entry: re.Pattern[str]) -> list[str]:
    """Names listed in a reference file: group 1 of `entry`, which by default is the first field of each line."""
    return [match[1] for match in entry.finditer(text)]


def reference_mismatches(declared: set[str], listed: list[str], reference_path: str) -> list[Item]:
    """Compare the declared names with the reference list, both ways, plus repeated reference entries."""
    items = [
        Item(reference_path, f"{name} is declared but missing from the reference", subject=name)
        for name in sorted(declared - set(listed))
    ]
    items += [
        Item(reference_path, f"{name} is in the reference but not declared", subject=name)
        for name in sorted(set(listed) - declared)
    ]
    items += [
        Item(reference_path, f"{name} is listed more than once in the reference", subject=name)
        for name, count in sorted(Counter(listed).items())
        if count > 1
    ]
    return items


def split_inherited(items: list[Item], touched: set[str]) -> tuple[list[Item], list[Item]]:
    """Separate problems about names the change touched from those that were already there."""
    own = [item for item in items if item.subject in touched]
    old = [
        Item(i.path, i.detail, i.line, i.subject, inherited=True) for i in items if i.subject not in touched
    ]
    return own, old


def touched_names(names: set[str], changed_text: str) -> set[str]:
    """Keep the names that appear in the lines a change added or removed."""
    words = set(re.findall(r"\w+", changed_text))
    return {
        name
        for name in names
        if name in words or (not _WORD.fullmatch(name) and mentions(changed_text, name))
    }


def _changed_text(context: Context, registry: Registry, paths: list[str]) -> str:
    changes = context.changes
    sources = [*paths, *([registry.reference] if registry.reference else [])]
    added = [text for path in sources for _, text in changes.added_lines(path)]
    return "\n".join([*added, *(text for path in sources for text in changes.removed_lines(path))])


def _check_registry(context: Context, registry: Registry) -> tuple[list[Item], list[Item], list[Item]]:
    paths = select(context.changes.tree, registry.files)
    found = [d for path in paths for d in declarations_in(path, context.changes.read(path), registry)]
    repeated = repeated_declarations(found)
    mismatches: list[Item] = []
    changed = select(context.changes.status, registry.files)
    deleted = any(context.changes.status[path] == "D" for path in changed)
    if registry.reference and (found or deleted):
        listed = reference_names(context.changes.read(registry.reference), registry.reference_name)
        mismatches = reference_mismatches({d.name for d in found}, listed, registry.reference)
    subjects = {item.subject for item in (*repeated, *mismatches)}
    touched = touched_names(subjects, _changed_text(context, registry, changed)) if subjects else set()
    own_repeats, old_repeats = split_inherited(repeated, touched)
    own_mismatches, old_mismatches = split_inherited(mismatches, touched)
    return own_repeats, own_mismatches, old_repeats + old_mismatches


def check(context: Context) -> list[Check]:
    repeats: list[Item] = []
    mismatches: list[Item] = []
    inherited: list[Item] = []
    for registry in context.config.registries:
        own_repeats, own_mismatches, old = _check_registry(context, registry)
        repeats += own_repeats
        mismatches += own_mismatches
        inherited += old
    return [
        rejecting("duplicate_declaration", repeats),
        rejecting("reference_mismatch", mismatches),
        warning("inherited_declaration", inherited),
    ]
