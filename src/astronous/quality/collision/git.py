"""Runs Git without changing anything in the repository it reads."""

import os
import subprocess
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from pathlib import Path

from astronous.common.errors import AdapterError

# Inherited from a hook, these would point every command at the wrong repository.
_PLACE_VARIABLES = ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR")
_STORAGE_VARIABLES = ("GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES")


@dataclass(frozen=True)
class Git:
    """Git commands at one path. New objects go to `objects`, outside the repository, when it is set."""

    path: Path
    timeout_seconds: int
    common_dir: Path | None = None
    objects: Path | None = None

    def run(
        self,
        *arguments: str,
        accept: Collection[int] = (0,),
        stdin: bytes | None = None,
        variables: Mapping[str, str] | None = None,
    ) -> str:
        """Return standard output.

        Raises:
            AdapterError: Git could not start, took too long, or exited with a code outside `accept`.
        """
        command = ["git", "--no-optional-locks", "--literal-pathspecs", "-C", str(self.path), *arguments]
        try:
            result = subprocess.run(
                command,
                input=stdin,
                stdin=subprocess.DEVNULL if stdin is None else None,
                capture_output=True,
                timeout=self.timeout_seconds,
                env=self._environment() | dict(variables or {}),
                check=False,
            )
        except subprocess.TimeoutExpired as error:
            raise AdapterError(
                f"git {arguments[0]} took over {self.timeout_seconds} s in {self.path}"
            ) from error
        except OSError as error:
            raise AdapterError(f"git could not start: {error}") from error
        if result.returncode not in accept:
            detail = result.stderr.decode(errors="replace").strip()[-200:]
            raise AdapterError(f"git {arguments[0]} failed in {self.path}: {detail}")
        return result.stdout.decode(errors="surrogateescape")

    def paths(self, *arguments: str) -> frozenset[str]:
        """Run a command that lists paths separated by null bytes."""
        return frozenset(self.run(*arguments).split("\0")) - {""}

    def resolve(self, reference: str) -> str | None:
        """Return the commit a reference points to, or None when it does not exist here."""
        found = self.run("rev-parse", "-q", "--verify", f"{reference}^{{commit}}", accept=(0, 1, 128))
        return found.strip() or None

    def _environment(self) -> dict[str, str]:
        environment = {
            key: value
            for key, value in os.environ.items()
            if key not in _PLACE_VARIABLES + _STORAGE_VARIABLES
        }
        if self.common_dir and self.objects:
            environment["GIT_OBJECT_DIRECTORY"] = str(self.objects)
            environment["GIT_ALTERNATE_OBJECT_DIRECTORIES"] = str(self.common_dir / "objects")
        return environment
