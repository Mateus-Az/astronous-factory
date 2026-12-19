"""Protected files and weakened tests.

Why: an agent that cannot make a test pass may be tempted to focus it, switch it off or loosen it. These are
cheap to see in the diff and expensive to find later.
"""

import re

from astronous.common.paths import same_place
from astronous.quality.precheck.config import Guards
from astronous.quality.precheck.context import Context
from astronous.quality.precheck.globs import matches
from astronous.quality.precheck.model import Check, Item, rejecting, warning


def _test_paths(context: Context) -> list[str]:
    return sorted(path for path in context.changes.status if matches(path, context.config.guards.test_globs))


def _protected(context: Context) -> list[Item]:
    if not context.changes.compares_to_base:
        return []
    patterns = tuple(same_place(pattern) for pattern in context.config.guards.protected)
    return [
        Item(path, "protected file changed; only a person changes it")
        for path in sorted(context.changes.status)
        if matches(same_place(path), patterns)
    ]


def _matching_lines(
    context: Context, paths: list[str], patterns: tuple[re.Pattern[str], ...]
) -> list[tuple[str, int, str]]:
    return [
        (path, number, text)
        for path in paths
        for number, text in context.changes.added_lines(path)
        if any(pattern.search(text) for pattern in patterns)
    ]


def _focused(context: Context, paths: list[str]) -> list[Item]:
    found = _matching_lines(context, paths, context.config.guards.focused)
    return [
        Item(path, "focused test hides the rest of the suite; remove the focus", n) for path, n, _ in found
    ]


def _disabled(context: Context, paths: list[str]) -> list[Item]:
    guards = context.config.guards
    found = _matching_lines(context, paths, guards.disabled)
    return [
        Item(path, "test switched off; fix it, or say why on the same line with `reason:`", number)
        for path, number, text in found
        if not guards.justification.search(text)
    ]


def count_assertions(lines: list[str], guards: Guards) -> int:
    return sum(1 for text in lines if guards.assertion.search(text))


def _fewer_assertions(context: Context, paths: list[str]) -> list[Item]:
    guards = context.config.guards
    items = []
    for path in paths:
        gained = count_assertions([text for _, text in context.changes.added_lines(path)], guards)
        lost = count_assertions(context.changes.removed_lines(path), guards)
        if lost > gained:
            items.append(
                Item(path, f"{gained} assertion(s) added and {lost} removed; confirm the test is not weaker")
            )
    return items


def check(context: Context) -> list[Check]:
    paths = _test_paths(context)
    return [
        rejecting("protected_file", _protected(context)),
        rejecting("focused_test", _focused(context, paths)),
        rejecting("disabled_test", _disabled(context, paths)),
        warning("test_integrity", _fewer_assertions(context, paths)),
    ]
