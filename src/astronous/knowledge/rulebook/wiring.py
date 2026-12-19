"""Connects the rulebook to the rest of the factory: its folder, the safety modules and Git.

The only file here that knows `guard`, `secrets_gate` and `precheck`. Everything else receives them as arguments.
"""

import os
import shlex
import sys
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime
from functools import cached_property
from pathlib import Path
from typing import Any

from astronous.common.clock import Clock, system_clock
from astronous.common.errors import ConfigError
from astronous.common.files import read_yaml, write_text
from astronous.common.paths import config_path
from astronous.common.trees import remove_tree
from astronous.knowledge.rulebook.change import MAX_FILE_BYTES, Change, read_content
from astronous.knowledge.rulebook.enforce import Report, Runner, check_change
from astronous.knowledge.rulebook.library import Rulebook
from astronous.knowledge.rulebook.model import Book, Problem, RulebookError, Skill
from astronous.knowledge.rulebook.render import Rendering, render
from astronous.knowledge.rulebook.select import Request, Selection, select
from astronous.knowledge.rulebook.service import with_project_rules
from astronous.knowledge.rulebook.settings import Settings, build_settings, load_settings
from astronous.quality.precheck.changes import list_changes, load_changes
from astronous.quality.precheck.config import load_config as load_precheck
from astronous.quality.precheck.git import Git, RepositoryError
from astronous.quality.precheck.runner import choose_base
from astronous.quality.roles import load_config as load_roles
from astronous.safety.guard import Guard
from astronous.safety.secrets_gate import Gate
from astronous.safety.secrets_gate import load_settings as load_secret_rules

_CONFIGURATION = "astronous.yaml"
_READ_AT_MOST = 10 * MAX_FILE_BYTES


class SafetyScreen:
    """Asks `secrets_gate` about contents and `guard` about commands. A person's rules cannot change either."""

    def __init__(self, home: Path, clock: Clock) -> None:
        self._environ = {**os.environ, "ASTRONOUS_HOME": str(home)}
        self._clock = clock

    @cached_property
    def _gate(self) -> Gate:
        """Read the rules of `secrets_gate` on first use: most commands only read, and they should answer at once."""
        path = config_path("secrets_gate", self._environ)
        today = datetime.fromtimestamp(self._clock(), UTC).date()
        return Gate(load_secret_rules(path if path.exists() else None), (), today)

    @cached_property
    def _guard(self) -> Guard:
        return Guard(self._environ, self._clock)

    def secrets(self, path: str, content: bytes) -> list[Problem]:
        """Return the places of secrets and of files that must not be stored, without showing any value."""
        lines = content.decode("utf-8", errors="replace").splitlines()
        found = [*self._gate.scan_name(path), *self._gate.scan_source_lines(path, lines)]
        return [
            Problem(
                f"{one.path}:{one.line or 1}", f"looks like a secret or personal data ({one.rule}); remove it"
            )
            for one in found
        ]

    def command(self, arguments: tuple[str, ...], folder: str) -> str:
        scope = {"worktree": folder} if folder else {}
        event = {"action": "command", "command": shlex.join(arguments), "current_dir": folder, "scope": scope}
        decision = self._guard.judge(event)
        if decision.internal_error:
            return f"the guard could not judge it ({decision.internal_error})"
        if decision.allowed:
            return ""
        return decision.violation.reason if decision.violation else "the guard denies it"

    def mask(self, text: str) -> str:
        return self._gate.mask_text(text).text


def read_settings(home: Path) -> Settings:
    """Read the options of this home: `rules.rulebook` in `astronous.yaml`, or `config/rulebook.yaml`.

    Raises:
        ConfigError: Both places have options, or one of them is wrong.
    """
    own_file = config_path("rulebook", {"ASTRONOUS_HOME": str(home)})
    shared = _section(_section(read_yaml(home / _CONFIGURATION, {}), "rules"), "rulebook")
    if not shared:
        return load_settings(own_file)
    if own_file.exists():
        raise ConfigError(
            f"the options are in {own_file} and in `rules.rulebook` of {_CONFIGURATION}; keep one"
        )
    return build_settings(shared)


def open_rulebook(home: Path, settings: Settings | None = None, clock: Clock = system_clock) -> Rulebook:
    """Return the rulebook of a factory home. Nothing is created until the first change."""
    options = settings or read_settings(home)
    folder = options.folder or home / "rulebook"
    return Rulebook(folder, home / "rulebook-state", SafetyScreen(home, clock), clock)


def make_runner(home: Path, settings: Settings, clock: Clock = system_clock) -> Runner:
    """Return what `check_change` needs to run patterns and commands."""
    screen = SafetyScreen(home, clock)
    return Runner(settings.command_seconds, settings.pattern_seconds, screen.command, screen.mask)


class OwnerRules:
    """What a worker needs, in two questions. Keep one for the whole process: it is safe for threads and reads a file
    again only when it changed."""

    def __init__(self, home: Path, settings: Settings | None = None, clock: Clock = system_clock) -> None:
        self.settings = settings or read_settings(home)
        self.rulebook = open_rulebook(home, self.settings, clock)
        self.runner = make_runner(home, self.settings, clock)
        self._command = agent_command(home)

    def book(self, project: str | None, folder: Path | None) -> Book:
        """Return what is in use, with the rules a trusted project carries when its folder is known."""
        book = self.rulebook.current()
        if not project or not folder:
            return book
        return with_project_rules(
            self.rulebook, book, project, folder, project in self.settings.trusted_projects
        )

    def explain(self, request: Request, folder: Path | None = None) -> tuple[Book, Selection, Rendering]:
        """Choose and write what an agent receives for this work."""
        book = self.book(request.project, folder)
        selection = select(book, request)
        return book, selection, render(selection, book, self.settings.max_bytes, self._command)

    def text_for(self, request: Request, folder: Path | None = None) -> str:
        """Return the rules and skills to put in the prompt of an agent; empty when there are none for it."""
        return self.explain(request, folder)[2].text

    def text_with_files(self, request: Request, folder: Path | None, into: Path) -> str:
        """Like `text_for`, for an agent that may run no command: the skills it names become files below `into`.

        Whatever was at `into` is removed first.
        """
        book = self.book(request.project, folder)
        rendering = render(
            select(book, request), book, self.settings.max_bytes, self._command, skill_folder=str(into)
        )
        # An earlier agent could write here: a link would send these files somewhere else, a file would be read as ours.
        if not remove_tree(into):
            raise RulebookError(f"{into} cannot be removed; end the program that uses it")
        for placed in rendering.items:
            skill = placed.chosen.item
            if not placed.fits or not isinstance(skill, Skill) or skill.origin:
                continue
            for path, content in self.rulebook.files(skill).items():
                text = content.decode("utf-8", errors="replace")
                write_text(into / skill.name / path.removeprefix(f"{skill.key}/"), text)
        return rendering.text

    def judge(self, project: str, change: Change) -> Report:
        """Judge a change by the enforced rules of the person."""
        book = self.book(project, change.folder)
        return check_change(book, Request(project=project), change, self.runner)


def agent_command(home: Path) -> tuple[str, ...]:
    """Return how an agent calls this module. `-P` keeps the project from hiding it behind a package of its own."""
    return (sys.executable, "-P", "-m", "astronous.knowledge.rulebook", "--home", str(home))


def change_since(folder: Path, base: str | None) -> Change:
    """Read what a worktree changed since it left `base`, committed or not."""
    options = load_precheck()
    # LIMIT: a file whose new and removed lines together pass 200 MB is taken as unchanged.
    limits = replace(options.limits, max_file_bytes=_READ_AT_MOST, ignored_globs=(), binary_suffixes=())
    git = Git(folder, limits.git_timeout_s)
    merge_base = git.merge_base(choose_base(git, base, options.base_candidates))
    listing = list_changes(git, limits, merge_base)
    patch = load_changes(git, limits, merge_base, listing)
    status = listing.status
    return Change(
        folder=git.root,
        paths=tuple(sorted(status)),
        deleted=frozenset(path for path, letter in status.items() if letter == "D"),
        added={path: tuple(patch.added_lines(path)) for path in status},
        read=lambda path: read_content(git.root, path),
    )


def project_files(folder: Path) -> tuple[Path, tuple[str, ...]] | None:
    """Return the root of the project that holds a folder, and its files in that folder; None outside Git."""
    here = folder.resolve()
    try:
        git = Git(here, load_precheck().limits.git_timeout_s)
    except RepositoryError:
        return None
    prefix = "" if here == git.root.resolve() else f"{here.relative_to(git.root.resolve()).as_posix()}/"
    return git.root, tuple(path for path in git.tree_paths() if path.startswith(prefix))


def local_project_files(home: Path) -> dict[str, tuple[str, ...]]:
    """Return the files of each configured project whose repository is a Git worktree on this machine."""
    projects = _projects(read_yaml(home / _CONFIGURATION, {}))
    found: dict[str, tuple[str, ...]] = {}
    for name, entry in projects.items():
        repository = entry.get("repository") if isinstance(entry, dict) else None
        if not isinstance(repository, str):
            continue
        folder = Path(repository).expanduser()
        tree = project_files(folder) if folder.is_dir() else None
        if tree:
            found[str(name)] = tree[1]
    return found


def known_names(home: Path) -> Mapping[str, tuple[str, ...]]:
    """Return the projects, roles and providers the factory knows, to notice a name that is written wrong."""
    roles = config_path("roles", {"ASTRONOUS_HOME": str(home)})
    names = {"role": tuple(load_roles(roles if roles.exists() else None).roles)}
    configuration = read_yaml(home / _CONFIGURATION, {})
    for field, entries in (
        ("project", _projects(configuration)),
        ("provider", _section(configuration, "providers")),
    ):
        if entries:
            names[field] = tuple(map(str, entries))
    return names


def _projects(configuration: object) -> dict[str, Any]:
    """Return the projects by the name their work has: one with several repositories gives `<project>-<repository>`."""
    found: dict[str, Any] = {}
    for name, entry in _section(configuration, "projects").items():
        repositories = _section(entry, "repositories")
        found |= {f"{name}-{part}": own for part, own in repositories.items()} or {name: entry}
    return found


def _section(value: object, name: str) -> dict[str, Any]:
    """Return a part of the configuration, or nothing: `astronous validate` is who explains a wrong one."""
    part = value.get(name) if isinstance(value, dict) else None
    return part if isinstance(part, dict) else {}
