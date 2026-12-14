"""Tests the change obliges, and tests the caller asked for that do not exist.

Why: a test run chosen from the changed files can miss the test that guards a mirrored contract, and a
misspelled test name wastes a whole build before anyone notices.
"""

import re

from astronous.quality.precheck.config import Mirror
from astronous.quality.precheck.context import Context
from astronous.quality.precheck.globs import matches
from astronous.quality.precheck.model import Check, Item, rejecting, warning
from astronous.quality.precheck.text import mentions

_TOKEN = re.compile(r"[\w-]+")


def required_by_mirrors(mirrors: tuple[Mirror, ...], changed: list[str]) -> dict[str, str]:
    """Map each required test to the first changed file that requires it."""
    required: dict[str, str] = {}
    for mirror in mirrors:
        trigger = next((path for path in changed if matches(path, mirror.when)), None)
        if trigger is None:
            continue
        for test in mirror.require:
            required.setdefault(test, trigger)
    return required


def missing_from_selection(required: dict[str, str], requested: frozenset[str] | None) -> list[Item]:
    """List required tests the caller left out; nothing to say when no selection was given."""
    if requested is None:
        return []
    return [
        Item(trigger, f'{trigger} changed, so test "{test}" must run; add it to the selection')
        for test, trigger in sorted(required.items())
        if test not in requested
    ]


def classify_requested(
    requested: frozenset[str], texts: list[str], declaration: re.Pattern[str]
) -> tuple[list[str], list[str]]:
    """Split requested names into (absent, only mentioned) given the text of the test sources.

    A name found by `declaration` is a real test and appears in neither list.
    """
    declared = {match[1] for text in texts for match in declaration.finditer(text)}
    undeclared = requested - declared
    tokens = {name for name in undeclared if _TOKEN.fullmatch(name)}
    only_text = {name for name in undeclared - tokens if any(mentions(text, name) for text in texts)}
    if tokens:
        only_text.update(match[0] for text in texts for match in _TOKEN.finditer(text) if match[0] in tokens)
    return sorted(undeclared - only_text), sorted(only_text)


def _unknown_tests(context: Context) -> tuple[list[Item], list[Item]]:
    catalog = context.config.tests
    if context.requested_tests is None or not catalog.sources:
        return [], []
    paths = [path for path in context.changes.tree if matches(path, catalog.sources)]
    texts = [context.changes.read(path) for path in paths]
    absent, only_text = classify_requested(context.requested_tests, texts, catalog.declaration)
    hint = "check the name against the test sources"
    return (
        [
            Item(name, f"requested test is not declared in any test source; {hint}", subject=name)
            for name in absent
        ],
        [
            Item(name, f"requested test appears only as text, not as a declared test; {hint}")
            for name in only_text
        ],
    )


def check(context: Context) -> list[Check]:
    changed = sorted(context.changes.status) if context.changes.compares_to_base else []
    required = required_by_mirrors(context.config.mirrors, changed)
    absent, only_text = _unknown_tests(context)
    return [
        rejecting("mirror_tests", missing_from_selection(required, context.requested_tests)).requiring(
            tuple(sorted(required))
        ),
        rejecting("unknown_test", absent),
        warning("undeclared_test", only_text),
    ]
