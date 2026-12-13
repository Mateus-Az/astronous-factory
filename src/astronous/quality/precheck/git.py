"""Runs `git` with an argument list and reads its output. The only place the module starts a process."""

import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import IO, cast

from astronous.common.errors import AstronousError


class RepositoryError(AstronousError):
    """Git is missing, the folder is not a repository or a git command failed."""


class Git:
    def __init__(self, root: Path) -> None:
        self.root = root

    def _command(self, args: tuple[str, ...]) -> list[str]:
        return ["git", "--no-optional-locks", "-c", "core.quotepath=off", "-C", str(self.root), *args]

    def run(self, *args: str) -> str:
        """Return standard output; raise `RepositoryError` with git's own message on failure."""
        try:
            done = subprocess.run(
                self._command(args), capture_output=True, text=True, encoding="utf-8", errors="replace"
            )
        except FileNotFoundError as error:
            raise RepositoryError(
                "git is not installed or not on PATH; install it to run the precheck"
            ) from error
        if done.returncode:
            raise RepositoryError(
                f"git {args[0]} failed in {self.root}: {done.stderr.strip()[:200]}; "
                "check that the path is a git worktree"
            )
        return done.stdout

    def succeeds(self, *args: str) -> bool:
        """Tell whether the command exits with zero; used for questions such as "does this ref exist"."""
        try:
            return subprocess.run(self._command(args), capture_output=True).returncode == 0
        except FileNotFoundError:
            return False

    def stream(self, *args: str) -> Iterator[str]:
        """Yield output lines as git prints them, so a very large diff never sits in memory whole."""
        command = self._command(args)
        try:
            process = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
        except FileNotFoundError as error:
            raise RepositoryError(
                "git is not installed or not on PATH; install it to run the precheck"
            ) from error
        output = cast(IO[str], process.stdout)
        with output:
            for line in output:
                yield line.rstrip("\n")
        if process.wait():
            raise RepositoryError(f"git {args[0]} failed in {self.root} (exit {process.returncode})")

    def head(self) -> str:
        return self.run("rev-parse", "HEAD").strip()

    def resolve(self, ref: str) -> str:
        """Return the commit a ref names, or raise `RepositoryError` naming the ref."""
        try:
            return self.run("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").strip()
        except RepositoryError as error:
            raise RepositoryError(
                f"base ref {ref!r} does not exist in {self.root}; pass --base with a ref that does"
            ) from error

    def merge_base(self, ref: str) -> str:
        return self.run("merge-base", ref, "HEAD").strip()

    def dirty_paths(self) -> list[str]:
        """Paths changed in the working tree but not committed, including new files."""
        raw = self.run("status", "--porcelain", "-z", "--no-renames", "--untracked-files=all")
        entries = [entry for entry in raw.split("\0") if entry]
        return sorted({entry[3:] for entry in entries if len(entry) > 3 and entry[2] == " "})

    def tree_paths(self) -> tuple[str, ...]:
        """Tracked and untracked (not ignored) files."""
        raw = self.run("ls-files", "-z", "--cached", "--others", "--exclude-standard")
        return tuple(sorted({path for path in raw.split("\0") if path}))

    def untracked_paths(self) -> list[str]:
        raw = self.run("ls-files", "-z", "--others", "--exclude-standard")
        return [path for path in raw.split("\0") if path]
