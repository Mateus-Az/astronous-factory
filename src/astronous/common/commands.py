"""What an outside program needs to start on this system: its words, its file and the variables every program expects.

Starts nothing. It uses only the standard library, so that a program that runs alone may load it.
"""

import os
import re
import shlex
import shutil
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path, PureWindowsPath

SYSTEM_VARIABLES = (
    *("SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "OS", "TEMP", "TMP"),
    *("PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "COMMONPROGRAMFILES"),
)
"""Without these, programs for Windows do not find its libraries, its shell, each other or a temporary folder."""
PERSON_VARIABLES = ("USERNAME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA")
"""Where Windows programs look for the home of the user, their settings and their logins."""
ANSWERS_127 = () if sys.platform == "win32" else ("env", "--")
"""In front of a command, it ends with 127 when the program does not exist. Windows has no `env`, and there the sandbox,
which has no other way to start a program than this process, answers so by itself."""
_PLAIN_WORD = re.compile(r"[\w%+=:./-]+")
_ASSIGNMENT = re.compile(r"([A-Za-z_]\w*)=(.*)", re.DOTALL)
_SCRIPTS = (".bat", ".cmd")
_SHELL_CHARACTERS = frozenset("&|<>^%\r\n")
_LONGEST_COMMAND = 32_766
_LONGEST_SCRIPT_COMMAND = 8_190
"""The limit of `cmd`, which reads a script."""


def split_command(text: str) -> list[str]:
    """Split a command into its arguments as a shell does. On Windows a backslash belongs to a path.

    Raises:
        ValueError: A quote is not closed.
    """
    words = shlex.shlex(text, posix=True, punctuation_chars=False)
    words.whitespace_split, words.commenters = True, ""
    words.escape = "" if sys.platform == "win32" else "\\"
    return list(words)


def without_env(
    argv: Sequence[str], environment: Mapping[str, str]
) -> tuple[Sequence[str], Mapping[str, str]]:
    """Read `env NAME=value program` as a program and its variables. Windows has no `env`."""
    if not argv or argv[0] != "env":
        return argv, environment
    given, rest = dict(environment), list(argv[1:])
    while rest and (pair := _ASSIGNMENT.fullmatch(rest[0])):
        given[pair[1]] = pair[2]
        del rest[0]
    if rest[:1] == ["--"]:
        del rest[0]
    return (rest, given) if rest else (argv, environment)


def shown(command: Sequence[str]) -> str:
    """Write a command as a person or an agent types it in the shell of this system."""
    return shown_on_windows(command) if sys.platform == "win32" else shlex.join(command)


def shown_on_windows(command: Sequence[str]) -> str:
    """Write it for PowerShell and for Git Bash at once, which both read paths with `/` and words in single quotes.

    LIMIT: a program whose path has a space starts with `&`, which only PowerShell reads; install it in a folder without.
    """
    words = [word.replace("\\", "/") if PureWindowsPath(word).is_absolute() else word for word in command]
    text = " ".join(word if _PLAIN_WORD.fullmatch(word) else _single_quoted(word) for word in words)
    return f"& {text}" if text.startswith("'") else text


def _single_quoted(word: str) -> str:
    return "'" + word.replace("'", "''") + "'"


if sys.platform == "win32":
    import subprocess

    def startable(
        argv: Sequence[str], folder: Path | None = None, environment: Mapping[str, str] | None = None
    ) -> list[str]:
        """Name the file of the program, as a terminal in `folder` finds it.

        Alone, Windows adds only `.exe`, while npm installs programs as `.cmd`, and it looks in the folder of this
        process for a program named with a path.

        Raises:
            OSError: The command cannot be passed on as it is written.
        """
        search = (os.environ if environment is None else environment).get("PATH")
        command = [_file_of(argv[0], folder, search) or argv[0], *argv[1:]]
        _refuse_what_changes(command)
        return command

    def _file_of(program: str, folder: Path | None, search: str | None) -> str | None:
        if "/" in program or "\\" in program:
            return shutil.which(str(Path(folder or "", program).absolute()))
        # One folder at a time, because `which` looks first in the current one, where a project may hold another `git`.
        places = [place for place in (search or os.defpath).split(os.pathsep) if Path(place).is_absolute()]
        return next(filter(None, (shutil.which(str(Path(place, program))) for place in places)), None)

    def _refuse_what_changes(command: Sequence[str]) -> None:
        is_script = command[0].lower().endswith(_SCRIPTS)
        # `cmd` reads a script, and would run what follows one of these characters as a command.
        if is_script and any(_SHELL_CHARACTERS & set(argument) for argument in command[1:]):
            raise OSError(
                f"{command[0]} is a script and an argument has one of & | < > ^ % or a line break; pass it in a file"
            )
        longest = _LONGEST_SCRIPT_COMMAND if is_script else _LONGEST_COMMAND
        if len(subprocess.list2cmdline(command)) > longest:
            raise OSError(
                f"the arguments of {command[0]} are longer than {longest} characters; pass them in a file"
            )

else:

    def startable(
        argv: Sequence[str], folder: Path | None = None, environment: Mapping[str, str] | None = None
    ) -> list[str]:
        """Return the command as it is: the system finds the program by itself."""
        return list(argv)
