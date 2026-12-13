"""The two outside programs the check uses: Git, and the user's test command. Argument lists only."""

import os
import signal
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from astronous.quality.mutation.errors import MutationError

OUTPUT_TAIL_BYTES = 4000
_GRACE_S = 1


@dataclass(frozen=True)
class CommandResult:
    """`returncode` is None when the command ran out of time and its process group was killed."""

    returncode: int | None
    output_tail: str


def git(worktree: Path, *args: str) -> str:
    """Return the standard output of `git -C worktree args`.

    Raises:
        MutationError: Git failed; the message holds the end of its error output.
    """
    command = ["git", "-C", str(worktree), "-c", "core.quotepath=false", "-c", "core.fsmonitor=false", *args]
    done = subprocess.run(
        command, capture_output=True, encoding="utf-8", errors="surrogateescape", check=False
    )
    if done.returncode:
        raise MutationError(f"git {' '.join(args[:2])} failed: {done.stderr.strip()[-200:]}")
    return done.stdout


def expand_command(template: Sequence[str], path: str) -> list[str]:
    """Replace `{file}` in every part of the command with the changed file's path."""
    return [part.replace("{file}", path) for part in template]


def run_command(
    argv: Sequence[str], cwd: Path, environ: Mapping[str, str], timeout_s: float
) -> CommandResult:
    """Run a command in its own process group and kill the whole group at the limit or on interruption."""
    with tempfile.TemporaryFile() as output:
        try:
            process = subprocess.Popen(
                list(argv),
                cwd=cwd,
                env=dict(environ),
                stdout=output,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError as error:
            raise MutationError(f"could not start {argv[0]!r} ({error}); check `command`") from error
        try:
            returncode: int | None = process.wait(timeout=max(timeout_s, 0.05))
        except subprocess.TimeoutExpired:
            returncode = None
        finally:
            _kill_group(process)
        output.seek(max(0, output.seek(0, os.SEEK_END) - OUTPUT_TAIL_BYTES))
        tail = output.read().decode("utf-8", "replace")
    return CommandResult(returncode, tail)


def _kill_group(process: subprocess.Popen[bytes]) -> None:
    for sent in (signal.SIGTERM, signal.SIGKILL):
        with suppress(ProcessLookupError):  # The group may already be gone.
            os.killpg(process.pid, sent)
        with suppress(subprocess.TimeoutExpired):
            process.wait(_GRACE_S)
