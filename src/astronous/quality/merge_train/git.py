"""Git operations of the merge train. Merges happen in the object store, so a crash leaves nothing half done."""

import subprocess
import tempfile
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from astronous.common.commands import startable
from astronous.common.trees import is_link
from astronous.quality.merge_train.environment import child_environment
from astronous.quality.merge_train.errors import InfrastructureError

TIMEOUT_S = 600
_TARGET_REF = "refs/merge-train/target"
# An agent can write to the settings of the clone, and both of these name programs that Git starts.
_NO_WATCHER = ("-c", "core.fsmonitor=false")
_NO_HOOKS = ("-c", "core.hooksPath=/dev/null")
# The user's Git configuration may add each of these to every match, and then no two are equal.
_BARE_MATCHES = ("--no-line-number", "--no-column", "--no-color", "--no-heading", "--no-break")


@dataclass(frozen=True)
class MergeAttempt:
    """A trial merge. `tree` holds the conflicted files with their markers when there are conflicts."""

    tree: str
    conflicts: tuple[str, ...]
    two_sided: frozenset[str]
    """Conflicted files that exist in the common ancestor and on both sides."""
    has_other_conflicts: bool
    """Something beyond the content of files clashed: a rename, a deletion, a mode."""


class Repository:
    """One local clone.

    Raises:
        InfrastructureError: From every method, when Git fails, times out or answers something unexpected.
    """

    def __init__(self, path: Path, remote: str, target: str) -> None:
        self._path = path
        self._remote = remote
        self._target = target

    def fetch_target(self) -> str:
        """Bring the target branch from the remote and return its commit. Touches no local branch."""
        self._run("fetch", "--quiet", "--no-tags", self._remote, f"+refs/heads/{self._target}:{_TARGET_REF}")
        return self._run("rev-parse", "--verify", _TARGET_REF)

    def push_target(self, base: str, commit: str) -> str:
        """Try to advance the target from `base`, where it must still be. Returns Git's complaint."""
        if not self.is_ancestor(base, commit):
            return f"{commit[:9]} does not contain {base[:9]}, so it would remove commits from the target"
        # A plain push also accepts a target that went back, and would restore what somebody removed from it.
        # The lease refuses that; it would allow a rewrite too, which is why the ancestor was checked first.
        target = f"refs/heads/{self._target}"
        lease = f"--force-with-lease={target}:{base}"
        result = self._start("push", "--quiet", lease, self._remote, f"{commit}:{target}")
        return result.stderr.strip()[-300:] if result.returncode else ""

    def missing(self, commits: Collection[str]) -> frozenset[str]:
        lines = self._run("cat-file", "--batch-check", stdin=_lines(commits)).splitlines()
        return frozenset(line.split()[0] for line in lines if line.split()[1] != "commit")

    def outside(self, commits: Collection[str], of: str) -> frozenset[str]:
        """Return which commits are not reachable from `of`, with one process for any number of them."""
        if not commits:
            return frozenset()
        listed = self._run("rev-list", "--stdin", stdin=_lines([*commits, f"^{of}"]))
        return frozenset(listed.split()) & frozenset(commits)

    def between(self, base: str, head: str) -> frozenset[str]:
        return frozenset(self._run("rev-list", f"{base}..{head}").split())

    def is_ancestor(self, commit: str, of: str) -> bool:
        result = self._start("merge-base", "--is-ancestor", commit, of)
        if result.returncode not in (0, 1):
            raise self._failure("merge-base", result)
        return result.returncode == 0

    def is_in_target(self, commit: str) -> bool:
        """Tell whether the target, as last fetched, contains a commit."""
        return self.is_ancestor(commit, _TARGET_REF)

    def tree_of(self, commit: str) -> str:
        return self._run("rev-parse", "--verify", f"{commit}^{{tree}}")

    def changed_files(self, revisions: str, patterns: Sequence[str] = ()) -> tuple[str, ...]:
        listed = self._run("diff", "--name-only", "-z", "--no-renames", revisions, "--", *patterns)
        return tuple(name for name in listed.split("\0") if name)

    def matches(self, revision: str, pattern: str, files: Sequence[str]) -> list[str]:
        """Return every text that matches an extended regular expression in the files of a revision."""
        result = self._start("grep", *_BARE_MATCHES, "-hoE", "-e", pattern, revision, "--", *files)
        if result.returncode not in (0, 1):
            raise self._failure("grep", result)
        return result.stdout.splitlines()

    def try_merge(self, ours: str, theirs: str) -> MergeAttempt:
        result = self._start(
            "-c", "merge.conflictStyle=diff3", "merge-tree", "--write-tree", "-z", ours, theirs
        )
        if result.returncode not in (0, 1) or not result.stdout:
            raise self._failure("merge-tree", result)
        return _parse_attempt(result.stdout)

    def read_file(self, tree: str, path: str) -> str | None:
        """Return a file that the tree has, or None when it is not UTF-8 text."""
        content = self._start_raw(["cat-file", "blob", f"{tree}:{path}"], b"")
        if content.returncode:
            raise InfrastructureError(
                f"git cat-file failed on {path}: {content.stderr.decode(errors='replace')[:200]}"
            )
        try:
            return content.stdout.decode()
        except UnicodeDecodeError:
            return None

    def replace_files(self, tree: str, contents: Mapping[str, str]) -> str:
        """Return a new tree with the given files replaced. Modes are kept."""
        with tempfile.TemporaryDirectory() as scratch:
            index = {"GIT_INDEX_FILE": str(Path(scratch) / "index")}
            self._run("read-tree", tree, environment=index)
            for path, text in contents.items():
                mode = self._run("ls-tree", "--format=%(objectmode)", tree, "--", f":(literal){path}")
                blob = self._run("hash-object", "-w", "--stdin", stdin=text)
                self._run("update-index", "--cacheinfo", f"{mode},{blob},{path}", environment=index)
            return self._run("write-tree", environment=index)

    def commit_merge(self, tree: str, parents: tuple[str, str], message: str) -> str:
        return self._run("commit-tree", tree, "-p", parents[0], "-p", parents[1], stdin=message)

    def keep(self, batch: int, commit: str) -> None:
        """Protect the stack of a batch from Git's garbage collection while it waits."""
        self._run("update-ref", f"refs/merge-train/batch-{batch}", commit)

    def release(self, batch: int) -> None:
        self._run("update-ref", "-d", f"refs/merge-train/batch-{batch}")

    def check_out(self, worktree: Path, commit: str) -> None:
        """Put a lane's worktree exactly at `commit`, creating it when needed. Ignored files, such as caches, stay.

        Raises:
            InfrastructureError: The directory is not a linked worktree of this repository, so its content may
                belong to somebody.
        """
        # A link could lead to a worktree of the same clone where somebody works, and cleaning it would lose that work.
        if is_link(worktree) or is_link(worktree / ".git"):
            raise InfrastructureError(f"{worktree} is a symbolic link; remove it, and the lane is made again")
        if not worktree.exists():
            worktree.parent.mkdir(parents=True, exist_ok=True)
            # Forced only to reuse the record of a lane whose directory was deleted; pruning would touch others.
            self._run("worktree", "add", "--quiet", "--force", "--detach", str(worktree), commit)
        self._require_own_worktree(worktree)
        lane = Repository(worktree, self._remote, self._target)
        # The caller holds the lane, so a lock found here belongs to a process that died.
        Path(lane._run("rev-parse", "--path-format=absolute", "--git-path", "index.lock")).unlink(
            missing_ok=True
        )
        lane._run("reset", "--quiet", "--hard")
        lane._run("checkout", "--quiet", "--detach", commit)
        # Forced twice to remove a repository that a test created. Submodules belong to the build.
        lane._run("clean", "-ffdq")
        leftover = lane._run("status", "--porcelain", "--ignore-submodules=all")
        if leftover:
            raise InfrastructureError(f"{worktree} is still dirty after a reset: {leftover[:200]}")

    def _require_own_worktree(self, worktree: Path) -> None:
        # Without its own `.git` file, Git would walk up and reset whatever repository contains the directory.
        command = ("rev-parse", "--path-format=absolute", "--git-common-dir")
        if not (worktree / ".git").is_file() or Repository(worktree, "", "")._run(*command) != self._run(
            *command
        ):
            raise InfrastructureError(
                f"{worktree} is not a worktree of {self._path}; move it away or change `worktrees_dir`"
            )

    def _run(self, *arguments: str, stdin: str = "", environment: Mapping[str, str] | None = None) -> str:
        result = self._start(*arguments, stdin=stdin, environment=environment)
        if result.returncode:
            raise self._failure(arguments[0], result)
        return result.stdout.strip("\n")

    def _start(
        self, *arguments: str, stdin: str = "", environment: Mapping[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        raw = self._start_raw(arguments, stdin.encode(errors="surrogateescape"), environment)
        # A path may hold bytes that are not UTF-8; they must survive to name the file in the next command.
        stdout, stderr = raw.stdout.decode(errors="surrogateescape"), raw.stderr.decode(errors="replace")
        return subprocess.CompletedProcess(raw.args, raw.returncode, stdout, stderr)

    def _start_raw(
        self, arguments: Sequence[str], stdin: bytes, environment: Mapping[str, str] | None = None
    ) -> subprocess.CompletedProcess[bytes]:
        # Only a push keeps its hooks: some projects upload large files there.
        settings = _NO_WATCHER if arguments[0] == "push" else (*_NO_WATCHER, *_NO_HOOKS)
        try:
            # In the terminal of the caller, where Git may ask a person for a password.
            return subprocess.run(
                startable(["git", *settings, "-C", str(self._path), *arguments]),
                input=stdin,
                capture_output=True,
                timeout=TIMEOUT_S,
                env={**child_environment(), **(environment or {})},
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise InfrastructureError(f"git {arguments[0]} did not run in {self._path}: {error}") from error

    def _failure(self, command: str, result: subprocess.CompletedProcess[str]) -> InfrastructureError:
        detail = printable(result.stderr or result.stdout).strip()[-300:] or f"exit code {result.returncode}"
        return InfrastructureError(f"git {command} failed in {self._path}: {detail}")


def printable(text: str) -> str:
    """Replace bytes that are not UTF-8, which Git allows in paths and the stored batch does not."""
    return text.encode(errors="replace").decode()


def _lines(items: Collection[str]) -> str:
    return "".join(f"{item}\n" for item in items)


def _parse_attempt(output: str) -> MergeAttempt:
    """Read `merge-tree -z`: the tree, one record per conflicted stage, an empty record, then the messages."""
    tree, *records = output.split("\0")
    boundary = records.index("") if "" in records else len(records)
    stages: dict[str, set[str]] = {}
    for record in records[:boundary]:
        entry, path = record.split("\t", 1)
        stages.setdefault(path, set()).add(entry.split()[2])
    return MergeAttempt(
        tree=tree,
        conflicts=tuple(stages),
        two_sided=frozenset(path for path, found in stages.items() if found == {"1", "2", "3"}),
        has_other_conflicts=any(
            kind != "CONFLICT (contents)" for kind in _conflict_kinds(records[boundary + 1 :])
        ),
    )


def _conflict_kinds(messages: list[str]) -> list[str]:
    """Each message is: number of paths, the paths, the kind, the text."""
    kinds, position = [], 0
    while position < len(messages) and messages[position].isdigit():
        position += int(messages[position]) + 1
        kinds.append(messages[position])
        position += 2
    return [kind for kind in kinds if kind.startswith("CONFLICT")]
