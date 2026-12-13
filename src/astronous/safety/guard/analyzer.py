"""Walks a command line: nested shells, substitutions, `cd`, remote commands, redirects, then applies each check.

It collects violations; ranking and the final verdict belong to `engine`.
"""

from __future__ import annotations

import posixpath
from collections.abc import Sequence

from astronous.safety.guard import checks, gitcheck
from astronous.safety.guard.context import Context, Walk
from astronous.safety.guard.model import RULE_RESOURCE, Violation
from astronous.safety.guard.shell import UNKNOWN, SimpleCommand, parse
from astronous.safety.guard.wrappers import unwrap

MAX_DEPTH = 3
"""Nested shells and substitutions are followed this deep; deeper text is left unjudged, never guessed."""

_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh"})
_REMOVERS = frozenset({"rm", "rmdir", "unlink", "trash", "trash-put", "shred"})
_COPIERS = frozenset({"cp", "mv", "install", "ln"})
_SSH_OPTIONS_WITH_VALUE = frozenset(
    [
        "-p",
        "-i",
        "-l",
        "-o",
        "-F",
        "-J",
        "-L",
        "-R",
        "-D",
        "-b",
        "-c",
        "-e",
        "-m",
        "-O",
        "-S",
        "-w",
        "-W",
        "-B",
        "-E",
        "-I",
    ]
)
_FIND_FILTERS = frozenset(
    [
        "-name",
        "-iname",
        "-path",
        "-ipath",
        "-regex",
        "-type",
        "-mtime",
        "-mmin",
        "-newer",
        "-size",
        "-empty",
        "-perm",
    ]
)
_FIND_EXEC = frozenset({"-exec", "-execdir", "-ok", "-okdir"})


def analyze(text: str, context: Context, walk: Walk, depth: int = 0) -> None:
    """Judge every simple command in `text`, appending violations to `walk.violations`."""
    if depth > MAX_DEPTH:
        return
    parsed = parse(text, context.environment)
    for command in parsed.commands:
        _judge(command, context, walk, depth)
    for inner in parsed.substitutions:
        analyze(inner, context, walk.fork(cwd=walk.cwd, remote=walk.remote), depth + 1)


def _add(walk: Walk, violation: Violation | None) -> None:
    if violation:
        walk.violations.append(violation)


def _judge(command: SimpleCommand, context: Context, walk: Walk, depth: int) -> None:
    _judge_redirects(command, context, walk)
    for word in command.words:
        _add(walk, checks.credential_violation(word, context))
    words = unwrap(command.words)
    if not words:
        return
    name, args = posixpath.basename(words[0]), words[1:]
    if name in _SHELLS:
        script = _inline_script(args)
        if script is not None:
            analyze(script, context, walk.fork(cwd=walk.cwd, remote=walk.remote), depth + 1)
            return
    elif name == "eval":
        analyze(" ".join(args), context, walk.fork(cwd=walk.cwd, remote=walk.remote), depth + 1)
        return
    elif name == "ssh":
        _judge_remote(args, context, walk, depth)
    elif name in ("cd", "pushd"):
        walk.cwd = _next_directory(args, context, walk.cwd)
    _apply_rules(name, args, context, walk)


def _judge_redirects(command: SimpleCommand, context: Context, walk: Walk) -> None:
    for operator, target in command.redirects:
        if operator == ">":
            _add(walk, checks.write_violation(target, context, walk))
            if not walk.remote and checks.is_forbidden_lock(target, context):
                _add(
                    walk,
                    context.violation(RULE_RESOURCE, target, f"opening {target} touches a shared lock"),
                )
        if operator in (">", "<"):
            _add(walk, checks.credential_violation(target, context))


def _inline_script(args: Sequence[str]) -> str | None:
    """Return the text after `-c` in `sh -c '...'`, or `None` when the shell runs something else."""
    for index, word in enumerate(args):
        if word.startswith("-") and not word.startswith("--") and "c" in word and index + 1 < len(args):
            return args[index + 1]
    return None


def _judge_remote(args: Sequence[str], context: Context, walk: Walk, depth: int) -> None:
    index = 0
    while index < len(args) and args[index].startswith("-"):
        index += 2 if args[index] in _SSH_OPTIONS_WITH_VALUE else 1
    if index + 1 < len(args):
        analyze(" ".join(args[index + 1 :]), context, walk.fork(cwd=None, remote=True), depth + 1)


def _next_directory(args: Sequence[str], context: Context, cwd: str | None) -> str | None:
    if list(args[-1:]) == ["-"]:
        return None
    targets = [arg for arg in args if not arg.startswith("-")] or [context.environment.get("HOME", UNKNOWN)]
    target = targets[0]
    if UNKNOWN in target or (cwd is None and not posixpath.isabs(target)):
        return None
    return posixpath.normpath(posixpath.join(cwd or "/", target))


def _apply_rules(name: str, args: Sequence[str], context: Context, walk: Walk) -> None:
    _add(walk, checks.process_violation(name, args, context))
    if not walk.remote:
        _add(walk, checks.resource_violation(name, args, context))
    if name == "git":
        _add(walk, gitcheck.git_violation(args, context, walk))
    elif name in _REMOVERS:
        _judge_removal(_removal_targets(args), context, walk)
    elif name == "find":
        _judge_find(args, context, walk)
    elif name == "tee":
        for target in (arg for arg in args if not arg.startswith("-")):
            _add(walk, checks.write_violation(target, context, walk))
    elif name in _COPIERS:
        operands = [arg for arg in args if not arg.startswith("-")]
        if len(operands) > 1:
            _add(walk, checks.write_violation(operands[-1], context, walk))


def _judge_removal(targets: Sequence[str], context: Context, walk: Walk) -> None:
    if walk.remote:
        return
    for target in targets:
        _add(walk, checks.removal_violation(target, context, walk))


def _removal_targets(args: Sequence[str]) -> list[str]:
    end = args.index("--") if "--" in args else len(args)
    return [word for word in args[:end] if not word.startswith("-")] + list(args[end + 1 :])


def _judge_find(args: Sequence[str], context: Context, walk: Walk) -> None:
    """Judge the start paths of a `find` that deletes; one that only lists is not a removal."""
    rest = list(args)
    while rest and rest[0] in ("-H", "-L", "-P"):
        rest = rest[1:]
    deletes = "-delete" in rest or any(
        flag in _FIND_EXEC and posixpath.basename(program) in _REMOVERS
        for flag, program in zip(rest, rest[1:], strict=False)
    )
    if walk.remote or not deletes:
        return
    check = (
        checks.filtered_removal_violation
        if any(word in _FIND_FILTERS for word in rest)
        else checks.removal_violation
    )
    stop = next((i for i, word in enumerate(rest) if word[:1] in ("-", "!", "(")), len(rest))
    for path in rest[:stop] or ["."]:
        _add(walk, check(path, context, walk))
