"""Chooses what to break: the lines a change added to production files. Reads a diff and file text only."""

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from itertools import islice

from astronous.quality.mutation.config import LanguageRule, MutationConfig
from astronous.quality.mutation.operators import Mutation, dead_lines, mutate_line

_HUNK = re.compile(r"@@ -\S+ \+(\d+)")


@dataclass(frozen=True)
class AddedLine:
    number: int
    text: str


def language_for(path: str, languages: tuple[LanguageRule, ...]) -> LanguageRule | None:
    """Return the rule whose extensions match the path, or None when the file is not code to mutate."""
    return next((rule for rule in languages if path.endswith(rule.extensions)), None)


def is_production_path(path: str, config: MutationConfig) -> bool:
    """Tell whether a path is code to mutate: a known language, outside tests, docs and vendored code."""
    return language_for(path, config.languages) is not None and not config.ignored_paths_pattern.search(path)


def parse_added_lines(diff: str, wanted: Callable[[str], bool]) -> dict[str, list[AddedLine]]:
    """Return the added lines of a zero-context unified diff, with new line numbers, for wanted paths."""
    added: dict[str, list[AddedLine]] = {}
    path: str | None = None
    number = 0
    in_header = False
    for raw in diff.split("\n"):
        line = raw.rstrip("\r")
        if line.startswith("diff --git "):
            in_header, path = True, None
        elif in_header and line.startswith("+++ "):
            path = _new_path(line, wanted)
        elif hunk := _HUNK.match(line):
            in_header, number = False, int(hunk[1])
        elif path and not in_header and line.startswith("+"):
            added.setdefault(path, []).append(AddedLine(number, line[1:]))
            number += 1
    return added


def _new_path(header: str, wanted: Callable[[str], bool]) -> str | None:
    if not header.startswith("+++ b/"):
        return None
    path = header[6:].rstrip("\t")
    return path if wanted(path) else None


def select_mutations(
    added: dict[str, list[AddedLine]],
    read_source: Callable[[str], str | None],
    config: MutationConfig,
) -> list[Mutation]:
    """Return up to `max_mutations` mutations in file and line order, never the same text twice.

    A line is skipped when the file changed since the diff, when it sits inside a docstring or block
    comment, or when it matches `skipped_lines_pattern`. A Python mutation that no longer compiles is dropped.
    """
    everything = (
        mutation
        for path, lines in sorted(added.items())
        for mutation in _file_mutations(path, lines, read_source, config)
    )
    return list(islice(everything, config.max_mutations))


def _file_mutations(
    path: str,
    lines: list[AddedLine],
    read_source: Callable[[str], str | None],
    config: MutationConfig,
) -> Iterator[Mutation]:
    rule = language_for(path, config.languages)
    source = read_source(path)
    if rule is None or source is None:
        return
    body = [line.rstrip("\r") for line in source.split("\n")]
    dead = dead_lines(source, rule.syntax)
    seen: set[tuple[int, str]] = set()
    for added in sorted(lines, key=lambda item: item.number):
        if not _is_current(added, body, dead, config):
            continue
        for operator, new_text in mutate_line(added.text, rule.syntax):
            if (added.number, new_text) in seen or not _still_valid(rule, path, body, added, new_text):
                continue
            seen.add((added.number, new_text))
            yield Mutation(path, added.number, operator, added.text.strip(), new_text.strip(), new_text)


def _is_current(added: AddedLine, body: list[str], dead: set[int], config: MutationConfig) -> bool:
    if added.number > len(body) or body[added.number - 1] != added.text or added.number in dead:
        return False
    return not config.skipped_lines_pattern.search(added.text)


def _still_valid(rule: LanguageRule, path: str, body: list[str], added: AddedLine, new_text: str) -> bool:
    if rule.syntax != "python":
        return True
    mutated = body[: added.number - 1] + [new_text] + body[added.number :]
    try:
        compile("\n".join(mutated).removeprefix("\ufeff"), path, "exec")
    except (SyntaxError, ValueError):
        return False
    return True
