"""Reads the rulebook folder and decides, file by file, whether the version on disk or the last good one is in use.

Changes nothing on disk. Secrets and forbidden commands are judged by the `Screen` the caller passes in.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Protocol

from astronous.knowledge.rulebook.folders import SKILL_FILE, Files, Found, read_rulebook
from astronous.knowledge.rulebook.history import History, InUse, digest_of
from astronous.knowledge.rulebook.model import Book, Item, Problem, Rule, RulebookError, Skill
from astronous.knowledge.rulebook.parse import parse_rule, parse_skill
from astronous.knowledge.rulebook.precedence import Conflict, find_conflicts
from astronous.knowledge.rulebook.system import is_link


class Screen(Protocol):
    """Safety checks that no rule can loosen."""

    def secrets(self, path: str, content: bytes) -> list[Problem]:
        """Return where the content holds a secret, never the secret."""

    def command(self, arguments: tuple[str, ...], folder: str) -> str:
        """Return why a command is forbidden, or an empty text."""


@dataclass
class Loaded:
    in_use: InUse
    items: dict[str, Item] = field(default_factory=dict)
    broken: dict[str, tuple[Problem, ...]] = field(default_factory=dict)
    problems: list[Problem] = field(default_factory=list)
    outside: dict[str, Files | None] = field(default_factory=dict)
    """Good edits that the journal does not have yet; None is a file that a person deleted."""
    gone: list[Problem] = field(default_factory=list)
    """Whole folders that are not there, though rules in use came from them."""

    def book(self) -> Book:
        broken = [problem for problems in self.broken.values() for problem in problems]
        return Book(
            rules=tuple(item for _, item in sorted(self.items.items()) if isinstance(item, Rule)),
            skills=tuple(item for _, item in sorted(self.items.items()) if isinstance(item, Skill)),
            allowed=self.in_use.allowed,
            problems=(*self.gone, *broken, *self.problems, *self.in_use.problems),
        )


class Loader:
    """Keeps what it parsed, so a change to one file does not parse the others again."""

    def __init__(self, folder: Path, history: History, screen: Screen) -> None:
        self._folder = folder
        self._history = history
        self._screen = screen
        self._parsed: dict[tuple[str, frozenset[tuple[str, str]]], Item | RulebookError] = {}

    def load(self) -> Loaded:
        """Read the folder and the journal. Changes nothing; `outside` says what still has to be recorded."""
        loaded = Loaded(self._history.read())
        found = read_rulebook(self._folder)
        loaded.problems += found.ignored
        edited: dict[str, Files] = {}
        for key, files in found.items.items():
            if snapshot_of(files) == loaded.in_use.versions.get(key):
                self._use(loaded, key, files)
            else:
                edited[key] = files
        for key, problem in found.broken.items():
            self._keep_last_good(loaded, key, (problem,))
        self._judge_missing(loaded, found)
        self._judge_edits(loaded, edited)
        self._forget_old_parses(loaded, edited)
        return loaded

    def _use(self, loaded: Loaded, key: str, files: Files) -> None:
        """Take an accepted version. It was valid once, so a failure here means the rules of the format changed."""
        try:
            loaded.items[key] = self._parse(key, files)
        except RulebookError as error:
            loaded.broken[key] = error.problems

    def _keep_last_good(self, loaded: Loaded, key: str, problems: tuple[Problem, ...]) -> None:
        version = loaded.in_use.versions.get(key)
        outcome = "it is not in use" if version is None else "the last good version stays in use"
        loaded.broken[key] = tuple(replace(one, message=f"{one.message}; {outcome}") for one in problems)
        if version is None:
            return
        try:
            loaded.items[key] = self._parse(key, self._history.files(version))
        except RulebookError as error:
            loaded.broken[key] += error.problems

    def _judge_missing(self, loaded: Loaded, found: Found) -> None:
        """Tell a deleted file from a folder that is not there, such as a disk that is not mounted."""
        for kind in ("rules", "skills"):
            missing = [
                key
                for key in loaded.in_use.versions.keys() - found.items.keys() - found.broken.keys()
                if key.startswith(f"{kind}/")
            ]
            if missing and (is_link(self._folder / kind) or not (self._folder / kind).is_dir()):
                advice = (
                    "this folder is gone and its last versions stay in use; create it, empty, to drop them"
                )
                loaded.gone.append(Problem(str(self._folder / kind), advice))
                for key in missing:
                    self._use(loaded, key, self._history.files(loaded.in_use.versions[key]))
            else:
                loaded.outside |= dict.fromkeys(missing)

    def _judge_edits(self, loaded: Loaded, edited: Mapping[str, Files]) -> None:
        for key, files in edited.items():
            try:
                loaded.items[key] = self.accept(key, files)
                loaded.outside[key] = files
            except RulebookError as error:
                self._keep_last_good(loaded, key, error.problems)
        # Each round takes back at least one edit, and without edits there is no conflict.
        while conflicts := self._conflicts_of_edits(loaded):
            for conflict in conflicts:
                key = conflict.rule.key
                if key in loaded.outside:
                    del loaded.items[key], loaded.outside[key]
                    self._keep_last_good(loaded, key, (Problem(f"{key}.md:1", str(conflict)),))

    def _conflicts_of_edits(self, loaded: Loaded) -> list[Conflict]:
        rules = [item for item in loaded.items.values() if isinstance(item, Rule)]
        return find_conflicts([rule for rule in rules if loaded.outside.get(rule.key)], rules)

    def accept(self, key: str, files: Files) -> Item:
        """Parse a version nobody accepted yet, and look for secrets and forbidden commands in it."""
        item = self._parse(key, files)
        self.refuse_unsafe(item, files)
        return item

    def refuse_unsafe(self, item: Item, files: Files) -> None:
        """Look for secrets and for a forbidden command.

        Raises:
            RulebookError: With the place of everything found, never with a secret.
        """
        problems = [
            problem
            for path, content in files.items()
            if self._history.content(digest_of(content)) is None
            for problem in self._screen.secrets(path, content)
        ]
        if isinstance(item, Rule) and item.check and item.check.kind == "command":
            reason = self._screen.command(item.check.value, "")
            refusal = Problem(f"{item.key}.md:1", f"the safety checks refuse its command: {reason}")
            problems += [refusal] if reason else []
        if problems:
            raise RulebookError(*problems)

    def _parse(self, key: str, files: Files) -> Item:
        known = (key, frozenset(snapshot_of(files).items()))
        if known not in self._parsed:
            try:
                self._parsed[known] = read_item(key, files)
            except RulebookError as error:
                self._parsed[known] = error
        result = self._parsed[known]
        if isinstance(result, RulebookError):
            raise RulebookError(*result.problems)
        return result

    def _forget_old_parses(self, loaded: Loaded, edited: Mapping[str, Files]) -> None:
        versions = {key: [version] for key, version in loaded.in_use.versions.items()}
        for key, files in edited.items():
            versions.setdefault(key, []).append(snapshot_of(files))
        wanted = {(key, frozenset(one.items())) for key, several in versions.items() for one in several}
        self._parsed = {known: item for known, item in self._parsed.items() if known in wanted}


def read_item(key: str, files: Files, origin: str = "") -> Item:
    """Parse the files of one item.

    Raises:
        RulebookError: With every problem found.
    """
    kind, _, name = key.partition("/")
    if kind == "rules":
        return parse_rule(name, files[f"{key}.md"], origin)
    folder = f"{key}/"
    others = {path.removeprefix(folder): content for path, content in files.items()}
    instructions = others.pop(SKILL_FILE)
    scripts = tuple(sorted(path for path, content in others.items() if content.startswith(b"#!")))
    digests = {path: digest_of(content) for path, content in others.items()}
    return parse_skill(name, instructions, digests, scripts, origin)


def snapshot_of(files: Files) -> dict[str, str]:
    return {path: digest_of(content) for path, content in files.items()}
