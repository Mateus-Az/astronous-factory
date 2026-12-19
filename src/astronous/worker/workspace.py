"""One local copy per repository, one separate tree per job, and the only places where the worker writes to a remote.

A tree borrows the objects of the local copy but has its own configuration, so an agent cannot change what the worker
runs. Nothing here decides whether work is good.
"""

import hashlib
import shutil
import threading
from collections.abc import Callable, Collection, Sequence
from pathlib import Path

from astronous.common.trees import remove_tree
from astronous.execution.system import GIT_CORE_SETTINGS, GIT_REF_OPTIONS
from astronous.worker.git import GitError, attempt, git


class Repository:
    """The local copy of one remote. Safe to use from several threads."""

    def __init__(self, path: Path, url: str) -> None:
        self.path = path
        self._url = url
        self._lock = threading.RLock()

    def fetch(self) -> None:
        """Bring every branch. Branches removed on the remote stay, because a job may still need them."""
        with self._lock:
            self._create()
            git(self.path, "fetch", "--quiet", "--no-tags", "--", self._url, "+refs/heads/*:refs/heads/*")

    def require(self, commits: Collection[str]) -> None:
        """Make sure the commits are here; the network is used only when one is missing.

        Raises:
            GitError: The remote does not have one of them either.
        """
        # Git writes a commit before its parents, so one that a running fetch brings is not complete yet.
        with self._lock:
            if self.path.exists() and all(self._has(commit) for commit in commits):
                return
            self.fetch()
            missing = [commit for commit in commits if not self._has(commit)]
        if missing:
            raise GitError(f"commit {missing[0]} is on no branch of the repository; it was never pushed")

    def check_out(self, commit: str, tree: Path) -> None:
        """Create `tree` with the files of `commit`, on no branch. Whatever was there is replaced."""
        self.require([commit])
        remove_tree(tree)
        tree.mkdir(parents=True)
        git(tree, "init", "--quiet")
        alternates = tree / ".git" / "objects" / "info" / "alternates"
        alternates.write_text(f"{(self.path / 'objects').as_posix()}\n", encoding="utf-8", newline="\n")
        git(tree, "remote", "add", "origin", str(self.path))
        git(tree, "remote", "set-url", "--push", "origin", "/dev/null/only-the-worker-pushes")
        for name, value in GIT_CORE_SETTINGS.items():
            git(tree, "config", f"core.{name}", value)
        self._share_merge_rules(tree)
        git(tree, "checkout", "--quiet", "--detach", commit)

    def _share_merge_rules(self, tree: Path) -> None:
        """Copy the merge drivers and attributes the owner set on the local copy: without them a batch merges as text."""
        attributes = self.path / "info" / "attributes"
        if attributes.is_file():
            shutil.copyfile(attributes, tree / ".git" / "info" / "attributes")
        found = attempt(
            self.path, "config", "--local", "--get-regexp", r"^merge\..+\.(name|driver|recursive)$"
        )
        for line in found.stdout.splitlines():
            key, _, value = line.partition(" ")
            git(tree, "config", key, value)

    def identity(self) -> dict[str, str]:
        """Return the author of this machine as variables, for a place that cannot read the user's settings."""
        found = {
            name: attempt(self.path, "config", f"user.{name}").stdout.strip() for name in ("name", "email")
        }
        return {
            f"GIT_{role}_{name.upper()}": value
            for role in ("AUTHOR", "COMMITTER")
            for name, value in found.items()
            if value
        }

    def collect(self, tree: Path, keep_as: str) -> str:
        """Take the commit an agent left in its tree and return it."""
        head = git(tree, "rev-parse", "--verify", "HEAD")
        with self._lock:
            git(self.path, "fetch", "--quiet", "--no-tags", "--", str(tree), f"+HEAD:refs/kept/{keep_as}")
        return head

    def is_ancestor(self, commit: str, of: str) -> bool:
        result = attempt(self.path, "merge-base", "--is-ancestor", commit, of)
        if result.returncode not in (0, 1):
            raise GitError(f"git merge-base failed: {result.stderr.strip()[-300:]}")
        return result.returncode == 0

    def contains(self, commit: str, earlier: str) -> bool:
        """Say whether `commit` was built on `earlier`; no when this machine never saw one of them."""
        return self._has(earlier) and self._has(commit) and self.is_ancestor(earlier, commit)

    def diff(self, base: str, tip: str) -> str:
        """Return what `tip` adds since it left `base`."""
        return git(self.path, "diff", "--no-color", "--no-ext-diff", "--no-textconv", f"{base}...{tip}", "--")

    def changed_files(self, tip: str, bases: Sequence[str]) -> list[str]:
        """Return the files `tip` changes since it left the first of `bases` that is on this machine."""
        base = next(commit for commit in bases if commit and self._has(commit))
        names = git(self.path, "diff", "--name-only", "-z", f"{base}...{tip}", "--")
        return [name for name in names.split("\0") if name]

    def history(self, base: str, tip: str) -> str:
        """Return every commit between two points as patches, in the form `secrets_gate` reads."""
        options = ("--no-color", "--no-ext-diff", "--no-textconv", "-U0", "--format=%x00%H")
        return git(self.path, "log", "-p", *options, f"{base}..{tip}", "--")

    def publish(self, commit: str, branch: str) -> None:
        """Create or advance a branch on the remote. Never forces."""
        git(self.path, "push", "--quiet", "--", self._url, f"{commit}:refs/heads/{branch}")

    def advance(self, branch: str, commit: str, expected: str) -> bool:
        """Move a branch from `expected` to `commit` in one step. Returns False when it is somewhere else.

        Raises:
            GitError: `commit` does not contain `expected`, or the remote cannot be reached.
        """
        if self.remote_tip(branch) == commit:
            return True
        if not self.is_ancestor(expected, commit):
            raise GitError(f"{commit} does not contain {expected}, so it would remove work from {branch}")
        lease = f"--force-with-lease=refs/heads/{branch}:{expected}"
        result = attempt(
            self.path, "push", "--quiet", lease, "--", self._url, f"{commit}:refs/heads/{branch}"
        )
        if result.returncode == 0:
            return True
        if self.remote_tip(branch) == expected:
            raise GitError(f"the remote refused the push to {branch}: {result.stderr.strip()[-300:]}")
        return self.remote_tip(branch) == commit

    def remote_tip(self, branch: str) -> str:
        """Ask the remote, with one small request, where a branch is; empty when it does not exist."""
        self._create()
        listed = git(self.path, "ls-remote", "--", self._url, f"refs/heads/{branch}")
        return listed.split("\t")[0] if listed else ""

    def _has(self, commit: str) -> bool:
        return attempt(self.path, "cat-file", "-e", f"{commit}^{{commit}}").returncode == 0

    def _create(self) -> None:
        with self._lock:
            if (self.path / "HEAD").exists():
                return
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if not self._link_from_this_disk():
                self.path.mkdir(exist_ok=True)
                # An older Git does not know the options of this system and keeps its own format.
                if attempt(self.path, "init", "--quiet", "--bare", *GIT_REF_OPTIONS).returncode:
                    git(self.path, "init", "--quiet", "--bare")
            # Trees borrow these objects, so nothing may collect them while a job runs.
            git(self.path, "config", "gc.auto", "0")

    def _link_from_this_disk(self) -> bool:
        """Take the objects of a repository in a local folder without a second copy of them, where the disk allows it.

        They are hard links, so they stay when the person's repository deletes them. One that borrows its own objects
        from elsewhere cannot promise that and is fetched like any other.
        """
        source = Path(self._url)
        if not source.is_absolute() or not source.is_dir():
            return False
        borrowed = attempt(source, "rev-parse", "--git-path", "objects/info/alternates")
        if borrowed.returncode or (source / borrowed.stdout.strip()).exists():
            return False
        partial = self.path.with_name(f"{self.path.name}.partial")
        remove_tree(partial)
        options = ("--quiet", "--bare", "--local", "--no-tags", "--template=", *GIT_REF_OPTIONS)
        if attempt(self.path.parent, "clone", *options, "--", str(source), str(partial)).returncode:
            remove_tree(partial)
            return False
        git(partial, "config", "--remove-section", "remote.origin")
        git(partial, "config", "gc.auto", "0")
        partial.rename(self.path)
        return True


class Repositories:
    """The local copies of this machine, one folder per address."""

    def __init__(self, root: Path) -> None:
        self._root = root
        self._known: dict[str, Repository] = {}
        self._lock = threading.Lock()

    def get(self, url: str) -> Repository:
        with self._lock:
            if url not in self._known:
                name = hashlib.sha256(url.encode()).hexdigest()[:20]
                self._known[url] = Repository(self._root / f"{name}.git", url)
            return self._known[url]


def retried(action: Callable[[], None], wait: Callable[[float], bool]) -> None:
    """Try an action again while the remote is away. `wait` sleeps and says whether to give up.

    Raises:
        GitError: The last failure.
    """
    for pause in (2.0, 10.0, 30.0, 60.0):
        try:
            return action()
        except GitError:
            if wait(pause):
                raise
    return action()
