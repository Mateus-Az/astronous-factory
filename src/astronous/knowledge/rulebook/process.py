"""Starts one program from a list of arguments, with a time limit and a short environment. No shell is involved."""

import os
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from astronous.common.commands import PERSON_VARIABLES, SYSTEM_VARIABLES
from astronous.common.groups import Group
from astronous.knowledge.rulebook.system import SCRIPT_VARIABLES

_PASSED_ON = (
    *("PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "TERM", "TMPDIR"),
    *SYSTEM_VARIABLES,
    *PERSON_VARIABLES,
)


@dataclass(frozen=True)
class Finished:
    """`code` is None when the program did not finish; `problem` then says why."""

    code: int | None
    output: bytes
    problem: str = ""


def short_environment(environ: Mapping[str, str]) -> dict[str, str]:
    """Keep only a known list, so a secret in the environment never reaches a check or a script."""
    return {name: environ[name] for name in _PASSED_ON if name in environ} | SCRIPT_VARIABLES


def run_limited(arguments: Sequence[str], folder: Path, seconds: float, given: bytes = b"") -> Finished:
    """Run a program to its end, or kill it and everything it started at the time limit.

    Args:
        given: What the program reads from its standard input.
    """
    # LIMIT: the output goes to a temporary file without a size limit; lift when one program fills the disk.
    with tempfile.TemporaryFile() as source, tempfile.TemporaryFile() as output:
        source.write(given)
        source.seek(0)
        try:
            process = Group(
                list(arguments),
                cwd=folder,
                env=short_environment(os.environ),
                stdin=source,
                stdout=output,
                stderr=subprocess.STDOUT,
            )
        except (OSError, ValueError) as error:
            return Finished(None, b"", f"could not start: {error}")
        problem = ""
        try:
            process.wait(seconds)
        except subprocess.TimeoutExpired:
            problem = f"took longer than {seconds:g} s"
        finally:
            if process.returncode is None:
                # LIMIT: a program that started its own session survives; lift with a control group per check.
                process.end_now()
                process.wait()
        output.seek(0)
        return Finished(None if problem else process.returncode, output.read(), problem)
