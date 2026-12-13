"""Runs `git` with an argument list and reads its output. The only place the module starts a process."""

import os
import subprocess
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import IO, cast

from astronous.common.errors import AstronousError

# Inherited from a hook, these would point every command at the wrong repository or change what a hunk looks like.
_PLACE_VARIABLES = ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_DIFF_OPTS")
_STORAGE_VARIABLES = ("GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES")
# An agent can write to the repository's settings, and a file system monitor there is a program Git starts.
_GLOBAL_OPTIONS = ("--no-optional-locks", "-c", "core.quotepath=off", "-c", "core.fsmonitor=false")
# Every option here undoes a setting that the user's own Git configuration may hold.
_PLAIN_DIFF = (
    "diff",
    "--no-renames",
    "--no-color",
    "--no-ext-diff",
    "--no-textconv",
    "--no-relative",
    "--submodule=short",
    "--inter-hunk-context=0",
    "--src-prefix=a/",
    "--dst-prefix=b/",
)


class RepositoryError(AstronousError):
    """Git is missing or hangs, the folder is not a repository or a git command failed."""


class Git:
    """Commands on the worktree that contains `folder`. Paths go in and out relative to its root."""

    def __init__(self, folder: Path, timeout_s: float) -> None:
        self._folder = folder
        self._timeout_s = timeout_s
        self.root = Path(self._run("rev-parse", "--show-toplevel").removesuffix("\n"))
        self._folder = self.root

    def head(self) -> str:
        return self._run("rev-parse", "HEAD").strip()

    def has_commit(self, ref: str) -> bool:
        return self._execute("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").returncode == 0

    def merge_base(self, ref: str) -> str:
        return self._run("merge-base", ref, "HEAD").strip()

    def status_since(self, commit: str) -> dict[str, str]:
        """Return the status letter of every tracked file that differs from a commit."""
        fields = self._run(*_PLAIN_DIFF, "--name-status", "-z", commit).split("\0")
        return {path: letter[:1] for letter, path in zip(fields[::2], fields[1::2], strict=False)}

    def patch_since(self, commit: str) -> Iterator[str]:
        """Yield the lines of a zero-context diff as git prints them, so a large one is never held whole."""
        with self._time_limited_process(*_PLAIN_DIFF, "-U0", commit) as process:
            for line in cast(IO[bytes], process.stdout):
                yield _decoded(line).removesuffix("\n").removesuffix("\r")
        if process.returncode:
            raise RepositoryError(
                f"git diff failed or ran over {self._timeout_s:g} s in {self.root} (exit {process.returncode})"
            )

    def dirty_paths(self) -> list[str]:
        """Paths changed in the working tree but not committed, including new files."""
        raw = self._run("status", "--porcelain", "-z", "--no-renames", "--untracked-files=all")
        return sorted({entry[3:] for entry in raw.split("\0") if len(entry) > 3 and entry[2] == " "})

    def tree_paths(self) -> tuple[str, ...]:
        """Tracked and untracked (not ignored) files."""
        raw = self._run("ls-files", "-z", "--cached", "--others", "--exclude-standard")
        return tuple(sorted({path for path in raw.split("\0") if path}))

    def untracked_paths(self) -> list[str]:
        raw = self._run("ls-files", "-z", "--others", "--exclude-standard")
        return [path for path in raw.split("\0") if path]

    def _run(self, *args: str) -> str:
        done = self._execute(*args)
        if done.returncode:
            raise RepositoryError(
                f"git {args[0]} failed in {self._folder}: {_decoded(done.stderr).strip()[:200]}; "
                "check that the path is a git worktree"
            )
        return _decoded(done.stdout)

    def _execute(self, *args: str) -> subprocess.CompletedProcess[bytes]:
        try:
            return subprocess.run(
                self._command(args),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                env=_environment(),
                timeout=self._timeout_s,
            )
        except FileNotFoundError as error:
            raise _missing_git() from error
        except subprocess.TimeoutExpired as error:
            raise RepositoryError(
                f"git {args[0]} took over {self._timeout_s:g} s in {self._folder}; raise `limits.git_timeout_s`"
            ) from error

    @contextmanager
    def _time_limited_process(self, *args: str) -> Iterator[subprocess.Popen[bytes]]:
        try:
            process = subprocess.Popen(
                self._command(args),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=_environment(),
            )
        except FileNotFoundError as error:
            raise _missing_git() from error
        limit = threading.Timer(self._timeout_s, process.kill)
        limit.start()
        try:
            with process:
                yield process
        finally:
            limit.cancel()

    def _command(self, args: tuple[str, ...]) -> list[str]:
        return ["git", *_GLOBAL_OPTIONS, "-C", str(self._folder), *args]


def _environment() -> dict[str, str]:
    ignored = {*_PLACE_VARIABLES, *_STORAGE_VARIABLES}
    return {name: value for name, value in os.environ.items() if name not in ignored}


def _decoded(output: bytes) -> str:
    """Keep bytes that are not UTF-8, so that a path read from git still opens the file."""
    return output.decode(errors="surrogateescape")


def _missing_git() -> RepositoryError:
    return RepositoryError("git is not installed or not on PATH; install it to run the precheck")
