"""Runs the few Git commands that deliver work. Never overwrites a commit the factory did not send."""

import os
import signal
import subprocess
import tempfile
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO

from astronous.delivery.host.model import HostError, HostUnavailableError

SECONDS_PER_COMMAND = 100.0
_KEPT_OUTPUT = 4 * 1024 * 1024
_BASE_COPY = "refs/astronous-host/base"


_INHERITED = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY")
"""Set when the factory itself is started from a Git hook; they would point these commands at another clone."""


@dataclass(frozen=True)
class _Done:
    code: int
    output: str
    errors: str


@dataclass(frozen=True)
class Remote:
    """A remote repository, reached from a local clone that has the commits."""

    clone: Path
    address: str
    environment: Mapping[str, str] = field(default_factory=dict, repr=False)

    def tips(self, *patterns: str) -> dict[str, str]:
        """Return the commit of each remote ref that matches."""
        done = self._run("ls-remote", "--quiet", "--", self.address, *patterns)
        if done.code:
            raise HostUnavailableError(f"cannot read the remote repository: {_tail(done.errors)}")
        rows = (line.split("\t") for line in done.output.splitlines() if "\t" in line)
        return {name: commit for commit, name in rows}

    def push_commit(self, branch: str, commit: str, ours: Collection[str]) -> None:
        """Point a branch to the commit; do nothing if it is already there.

        Raises:
            HostError: The commit is not in the clone, or the branch holds a commit that would be lost.
        """
        ref = f"refs/heads/{branch}"
        tip = self.tips(ref).get(ref, "")
        if tip == commit:
            return
        if not self._has(commit):
            # A worker, maybe on another machine, pushed it to a branch of its own.
            self._run("fetch", "--quiet", "--no-tags", "--no-write-fetch-head", "--", self.address, commit)
        if not self._has(commit):
            raise HostError(f"commit {commit[:12]} is not in {self.clone}; fetch it there first")
        if tip and tip not in ours and not self.contains(commit, tip):
            raise HostError(
                f"{branch} holds {tip[:12]}, which the factory did not send; merge or remove it first"
            )
        self._push(commit, ref, tip)

    def push_text(self, ref: str, text: str) -> None:
        """Make a ref point to a text. The same text has the same id, so repeating changes nothing."""
        blob = self._checked("hash-object", "-w", "--stdin", given=text).strip()
        tip = self.tips(ref).get(ref, "")
        if tip != blob:
            self._push(blob, ref, tip)

    def fetch_base(self, branch: str) -> None:
        source = f"+refs/heads/{branch}:{_BASE_COPY}"
        self._checked("fetch", "--quiet", "--no-tags", "--no-write-fetch-head", "--", self.address, source)

    def base_contains(self, commit: str) -> bool:
        return self.contains(_BASE_COPY, commit)

    def contains(self, tip: str, commit: str) -> bool:
        return self._run("merge-base", "--is-ancestor", commit, tip).code == 0

    def _has(self, commit: str) -> bool:
        return self._run("cat-file", "-e", f"{commit}^{{commit}}").code == 0

    def _push(self, source: str, ref: str, expected: str) -> None:
        lease = f"--force-with-lease={ref}:{expected}"
        done = self._run("push", "--quiet", "--no-verify", lease, "--", self.address, f"{source}:{ref}")
        if done.code:
            raise HostError(f"the push to {ref} was refused: {_tail(done.errors)}")

    def _checked(self, *arguments: str, given: str = "") -> str:
        done = self._run(*arguments, given=given)
        if done.code:
            raise HostError(f"git {arguments[0]} failed: {_tail(done.errors)}")
        return done.output

    def _run(self, *arguments: str, given: str = "") -> _Done:
        command = ["git", "-C", str(self.clone), *arguments]
        inherited = {name: value for name, value in os.environ.items() if name not in _INHERITED}
        environment = {**inherited, **self.environment, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}
        with _file() as output, _file() as errors, _file() as source:
            source.write(given.encode())
            source.seek(0)
            try:
                process = subprocess.Popen(
                    command,
                    stdin=source,
                    stdout=output,
                    stderr=errors,
                    env=environment,
                    start_new_session=True,
                )
            except OSError as error:
                raise HostError(f"cannot start git: {error}") from error
            code = _wait(process, arguments[0])
            return _Done(code, _read(output), _read(errors))


def _file() -> IO[bytes]:
    return tempfile.TemporaryFile()


def _read(stream: IO[bytes]) -> str:
    stream.seek(0)
    return stream.read(_KEPT_OUTPUT).decode(errors="replace")


def _wait(process: "subprocess.Popen[bytes]", name: str) -> int:
    try:
        return process.wait(SECONDS_PER_COMMAND)
    except subprocess.TimeoutExpired as error:
        raise HostUnavailableError(f"git {name} took more than {SECONDS_PER_COMMAND:.0f} s") from error
    finally:
        if process.returncode is None:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()


def _tail(output: str) -> str:
    return " ".join(output.split())[-300:] or "no message"
