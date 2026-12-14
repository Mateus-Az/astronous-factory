"""Reads Git to tell what is merged. Never fetches, and never writes to the repository."""

import os
import subprocess
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from astronous.common.errors import StateError
from astronous.engine.state.model import Branch

TIMEOUT_S = 60
_BRANCH_SPACES = ("refs/heads/", "refs/remotes/")


@dataclass(frozen=True)
class Tip:
    commit: str
    ahead: int
    """Commits outside the base, merge commits included."""


@dataclass(frozen=True)
class Proof:
    merged: bool
    reason: str
    missing: int = 0
    """Commits outside the base, merge commits left out."""


def _environment() -> dict[str, str]:
    """Return an environment in which Git answers about the given clone, with its real history.

    A variable such as `GIT_DIR`, set inside a hook, names another repository. Replacement objects and grafts live in the
    clone, where an agent can write, and could present a branch as merged.
    """
    inherited = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith("GIT_") or name.startswith("GIT_CONFIG")
    }
    return {**inherited, "GIT_NO_REPLACE_OBJECTS": "1", "GIT_GRAFT_FILE": os.devnull}


class Repository:
    """One local clone.

    Raises:
        StateError: From every method, when Git fails or a revision does not exist.
    """

    def __init__(self, path: Path) -> None:
        self._path = path

    def tips(self, base: str, branch: str = "") -> dict[str, Tip]:
        """Return the tip of each local and remote branch, or of one branch, with a single Git process."""
        spaces = [space + branch for space in _BRANCH_SPACES]
        line_format = f"%(refname) %(objectname) %(ahead-behind:{self.commit(base)})"
        tips: dict[str, Tip] = {}
        for line in self._run("for-each-ref", f"--format={line_format}", *spaces).splitlines():
            reference, commit, ahead, _behind = line.split(" ")
            # Local branches come first and win over a remote branch of the same short name, as in Git.
            tips.setdefault(reference.split("/", 2)[2], Tip(commit, int(ahead)))
        return tips

    def commit(self, revision: str) -> str:
        return self._run("rev-parse", "--verify", "--end-of-options", f"{revision}^{{commit}}")

    def ahead(self, base: str, commit: str) -> int:
        return int(self._run("rev-list", "--count", f"{base}..{commit}", "--"))

    def merge_base(self, one: str, other: str) -> str:
        return self._run("merge-base", one, other)

    def prove(self, base: str, branch: Branch) -> Proof:
        """Tell whether the work of a branch is in the base, and why. When in doubt, it is not.

        Uses `commit`, `start_commit` and `work_commit` of the branch; the last two may be empty.
        """
        # LIMIT: squashed and rebased merges read as missing, and a revert in the base still reads as merged;
        # lift it by comparing content once a flow needs those merge styles.
        commit, start = branch.commit, branch.start_commit
        if not commit:
            return Proof(False, "no commit known")
        if start and self._is_ancestor(commit, start):
            return Proof(False, "no commit since the round started")
        missing = int(self._run("rev-list", "--count", "--no-merges", f"{base}..{commit}", "--"))
        if missing:
            return Proof(False, f"{missing} commit(s) missing from {base}", missing)
        if not self._is_ancestor(commit, base):
            return self._prove_leftover_merges(base, branch)
        if branch.work_commit and self._is_ancestor(branch.work_commit, base):
            return Proof(True, f"the commit is an ancestor of {base}")
        # A branch that only moved forward to the base is an ancestor too; merged work enters by the second parent.
        if commit in self._main_line(base, start):
            return Proof(
                False, f"the branch points at a commit of {base} itself; no work of its own was seen"
            )
        return Proof(True, f"the commit is an ancestor of {base}")

    def _prove_leftover_merges(self, base: str, branch: Branch) -> Proof:
        if not self._merge_changes_nothing(base, branch.commit):
            return Proof(False, f"a merge commit has content missing from {base}")
        if not self._has_own_work(base, branch):
            return Proof(False, f"the branch only merged {base}; no work of its own was seen")
        return Proof(True, f"every commit is in {base}; only empty merges are outside")

    def _has_own_work(self, base: str, branch: Branch) -> bool:
        """Tell whether the branch still holds work seen before, or has a commit that the base line does not."""
        if branch.work_commit and self._is_ancestor(branch.work_commit, branch.commit):
            return True
        lines = ("--first-parent", "--exclude-first-parent-only", branch.commit, f"^{base}")
        since = [f"^{branch.start_commit}"] if branch.start_commit else []
        return bool(self._run("rev-list", "-1", "--no-merges", *lines, *since, "--"))

    def _merge_changes_nothing(self, base: str, commit: str) -> bool:
        objects = self._run("rev-parse", "--path-format=absolute", "--git-path", "objects")
        with tempfile.TemporaryDirectory() as scratch:
            # The trial merge creates objects; they go to the scratch directory instead of the repository.
            environment = {"GIT_OBJECT_DIRECTORY": scratch, "GIT_ALTERNATE_OBJECT_DIRECTORIES": objects}
            trial = self._start("merge-tree", "--write-tree", base, commit, environment=environment)
        if trial.returncode not in (0, 1):
            raise self._failure("merge-tree", trial)
        tree = self._run("rev-parse", "--verify", "--end-of-options", f"{base}^{{tree}}")
        return trial.returncode == 0 and trial.stdout.split()[0] == tree

    def _main_line(self, base: str, start: str) -> set[str]:
        since = [f"^{start}"] if start else []
        return set(self._run("rev-list", "--first-parent", base, *since, "--").splitlines())

    def _is_ancestor(self, commit: str, of: str) -> bool:
        result = self._start("merge-base", "--is-ancestor", commit, of)
        if result.returncode not in (0, 1):
            raise self._failure("merge-base", result)
        return result.returncode == 0

    def _run(self, *arguments: str) -> str:
        result = self._start(*arguments)
        if result.returncode:
            raise self._failure(arguments[0], result)
        return result.stdout.strip()

    def _start(
        self, *arguments: str, environment: Mapping[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        try:
            return subprocess.run(
                ["git", "-C", str(self._path), *arguments],
                capture_output=True,
                encoding="utf-8",
                errors="surrogateescape",
                timeout=TIMEOUT_S,
                env={**_environment(), **(environment or {})},
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise StateError(f"git {arguments[0]} did not run in {self._path}: {error}") from error

    def _failure(self, command: str, result: subprocess.CompletedProcess[str]) -> StateError:
        detail = result.stderr.strip()[:200] or f"exit code {result.returncode}"
        return StateError(f"git {command} failed in {self._path}: {detail}")
