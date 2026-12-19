"""Finds the commands that really run behind assignments and wrapper commands such as `env`, `sudo` or `timeout`."""

from __future__ import annotations

import shlex
from collections.abc import Sequence
from dataclasses import dataclass

from astronous.safety.guard import winpaths
from astronous.safety.guard.options import OptionSyntax, is_option, read_option
from astronous.safety.guard.shell import ASSIGNMENT, CONTROL_WORDS


@dataclass(frozen=True)
class _Wrapper:
    syntax: OptionSyntax = OptionSyntax()
    operands: int = 0
    """Words of its own that come before the command, such as the duration of `timeout`."""

    takes_assignments: bool = False
    joins_words: bool = False
    """The words after the options are joined and given to a shell."""

    script_options: tuple[str, ...] = ()
    """Options whose value is a command line."""

    chdir_options: tuple[str, ...] = ()
    """Options whose value changes the working directory for the wrapped command."""


@dataclass(frozen=True)
class Unwrapped:
    layers: tuple[tuple[str, ...], ...]
    """The wrappers, outermost first, then the command they run."""

    script: str | None = None
    """A command line that the innermost layer gives to a shell."""

    layer_chdirs: tuple[str | None, ...] = ()
    """Directory change applied by each wrapper layer, aligned with `layers`."""


def _options(valued: str, *long_names: str) -> OptionSyntax:
    return OptionSyntax(valued, valued_long=frozenset(f"--{name}" for name in long_names))


_ANY_NUMBER = 1_000
_WRAPPERS: dict[str, _Wrapper] = {
    "env": _Wrapper(
        _options("uCS", "unset", "chdir", "split-string"),
        takes_assignments=True,
        script_options=("-S", "--split-string"),
        chdir_options=("-C", "--chdir"),
    ),
    "sudo": _Wrapper(
        _options("ughpCDRTUrt", "user", "group", "host", "prompt", "chdir", "chroot", "other-user"),
        takes_assignments=True,
        chdir_options=("-D", "--chdir"),
    ),
    "doas": _Wrapper(_options("uC")),
    "su": _Wrapper(
        _options("cCgGsw", "command", "session-command", "group", "supp-group", "shell"),
        operands=_ANY_NUMBER,
        script_options=("-c", "-C", "--command", "--session-command"),
    ),
    "nice": _Wrapper(_options("n", "adjustment")),
    "ionice": _Wrapper(_options("cnpPu", "class", "classdata")),
    "time": _Wrapper(_options("fo", "format", "output")),
    "timeout": _Wrapper(_options("sk", "signal", "kill-after"), operands=1),
    "xargs": _Wrapper(_options("nIPdLsEa", "max-args", "max-procs", "delimiter", "max-chars", "arg-file")),
    "nohup": _Wrapper(),
    "command": _Wrapper(),
    "exec": _Wrapper(_options("a")),
    "setsid": _Wrapper(),
    "builtin": _Wrapper(),
    "busybox": _Wrapper(),
    "stdbuf": _Wrapper(_options("ioe", "input", "output", "error")),
    "chroot": _Wrapper(operands=1),
    "taskset": _Wrapper(operands=1),
    "unshare": _Wrapper(),
    "strace": _Wrapper(_options("abeEIoOpPsSuUX", "output", "trace")),
    "flock": _Wrapper(
        _options("wEc", "timeout", "wait", "conflict-exit-code", "command"),
        operands=1,
        script_options=("-c", "--command"),
    ),
    "systemd-run": _Wrapper(
        _options("pHMu", "unit", "property", "slice", "description", "uid", "gid", "setenv")
    ),
    "watch": _Wrapper(_options("n", "interval"), joins_words=True),
    "parallel": _Wrapper(_options("jSaINnLP", "jobs", "arg-file", "colsep"), joins_words=True),
    "script": _Wrapper(
        _options("cEIOBTmo", "command"), operands=_ANY_NUMBER, script_options=("-c", "--command")
    ),
}


def strip_prefixes(words: Sequence[str]) -> list[str]:
    """Drop what may come before a command: control words, assignments and the name of a function being defined."""
    index = 0
    while index < len(words):
        if words[index] == "function":
            index += 2
        elif words[index] in CONTROL_WORDS or ASSIGNMENT.match(words[index]):
            index += 1
        else:
            break
    return list(words[index:])


def unwrap(words: Sequence[str]) -> Unwrapped:
    """Return every command the words start, from the outermost wrapper to the one that does the work.

    `command -v name` only looks a command up, so it starts nothing.
    """
    layers: list[tuple[str, ...]] = []
    layer_chdirs: list[str | None] = []
    current = strip_prefixes(words)
    while current:
        name = winpaths.command_name(current[0])
        if name == "command" and _is_command_lookup(current):
            break
        layers.append(tuple(current))
        wrapper = _WRAPPERS.get(name)
        if wrapper is None:
            layer_chdirs.append(None)
            break
        inner, chdir = _wrapped(wrapper, current)
        layer_chdirs.append(chdir)
        if isinstance(inner, str):
            return Unwrapped(tuple(layers), inner, tuple(layer_chdirs))
        current = strip_prefixes(inner)
    return Unwrapped(tuple(layers), layer_chdirs=tuple(layer_chdirs))


def _is_command_lookup(words: Sequence[str]) -> bool:
    for word in words[1:]:
        if word == "--" or not is_option(word):
            return False
        if "v" in word[1:] or "V" in word[1:]:
            return True
    return False


def _wrapped(wrapper: _Wrapper, words: Sequence[str]) -> tuple[list[str] | str, str | None]:
    """Return the wrapped command (or shell line) and any directory change requested by the wrapper."""
    index, operands, options_ended = 1, wrapper.operands, False
    chdir: str | None = None
    while index < len(words):
        word = words[index]
        if word == "--" and not options_ended:
            options_ended = True
            index += 1
        elif is_option(word) and not options_ended:
            option = read_option(words, index, wrapper.syntax)
            index += option.words
            if option.name in wrapper.chdir_options and option.value is not None:
                chdir = option.value
            if option.name in wrapper.script_options and option.value is not None:
                return " ".join((option.value, shlex.join(words[index:]))), chdir
        elif wrapper.takes_assignments and ASSIGNMENT.match(word):
            index += 1
        elif operands:
            operands -= 1
            index += 1
        else:
            break
    rest = list(words[index:])
    return (" ".join(rest) if wrapper.joins_words else rest), chdir
