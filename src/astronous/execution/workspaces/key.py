"""Names a prepared tree by everything that decides its content, so equal facts find the same template."""

import hashlib
import json
from fnmatch import fnmatchcase
from pathlib import Path

from astronous.common.errors import ConfigError
from astronous.execution.workspaces.checkout import require_commit
from astronous.execution.workspaces.environment import command_environment
from astronous.execution.workspaces.git import git
from astronous.execution.workspaces.model import Command, PrepareError, Project, Runner

_LAYOUT = 1
"""Raise it when templates built by an older version must not be used."""
_VERSION_TIMEOUT_S = 30


def compute_key(project: Project, commit: str, run: Runner) -> str:
    """Hash the repository, the prepare commands, the tool versions and the key files of a commit."""
    facts = {
        "layout": _LAYOUT,
        "project": project.name,
        "repository": str(project.repository),
        "prepare": project.prepare,
        "environment": dict(project.environment),
        "versions": [_version(project, command, run) for command in project.versions],
        "files": find_key_files(project, commit),
    }
    return hashlib.sha256(json.dumps(facts, sort_keys=True).encode("utf-8", "surrogateescape")).hexdigest()[
        :32
    ]


def find_key_files(project: Project, commit: str) -> dict[str, str]:
    """Return the files that decide the result, with the hash of their content."""
    require_commit(commit)
    if not project.key_files:
        return {}
    exact = all(not set(pattern) & set("*?[") and "/" in pattern for pattern in project.key_files)
    paths = project.key_files if exact else ()
    listing = git(project.repository, "ls-tree", "-r", "-z", "--full-tree", commit, "--", *paths)
    entries = (entry.split("\t", 1) for entry in listing.split("\0") if entry)
    return {name: about for about, name in entries if any(_fits(name, item) for item in project.key_files)}


def require_key_files(project: Project, commit: str) -> None:
    """Refuse a pattern that finds nothing, because a misspelled name would keep an old template alive.

    Raises:
        ConfigError: Names the pattern.
    """
    names = find_key_files(project, commit)
    for pattern in project.key_files:
        if not any(_fits(name, pattern) for name in names):
            raise ConfigError(
                f"projects.{project.name}.key_files: no file fits {pattern!r} at {commit[:12]}; correct or remove it"
            )


def _fits(name: str, pattern: str) -> bool:
    """A pattern without a slash fits a file name in any folder; one with a slash fits the whole path."""
    return fnmatchcase(name if "/" in pattern else Path(name).name, pattern.removeprefix("/"))


def _version(project: Project, command: tuple[str, ...], run: Runner) -> str:
    environment = command_environment(project)
    ended = run(Command(command, project.repository, environment, _VERSION_TIMEOUT_S, trusted=True))
    if ended.exit_code:
        raise PrepareError(
            f"projects.{project.name}.versions: {' '.join(command)} failed: {ended.output[-300:]}"
        )
    return ended.output
