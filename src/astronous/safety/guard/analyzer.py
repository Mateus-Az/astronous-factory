"""Walks a command line: nested shells, substitutions, `cd`, remote commands, redirects, then applies each check.

It collects violations; ranking and the final verdict belong to `engine`.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import replace

from astronous.safety.guard import checks, gitcheck, windows, winpaths
from astronous.safety.guard.context import Context, Walk, change_directory
from astronous.safety.guard.model import RULE_RESOURCE, Violation
from astronous.safety.guard.options import OptionSyntax, is_option, read_option
from astronous.safety.guard.shell import ASSIGNMENT, UNKNOWN, SimpleCommand, simple_commands
from astronous.safety.guard.targets import is_remover, removed_paths, written_paths
from astronous.safety.guard.wrappers import strip_prefixes, unwrap

MAX_DEPTH = 10
"""Nested shells and substitutions are followed this deep; deeper text is left unjudged, never guessed."""

_SHELLS = frozenset({"sh", "bash", "rbash", "zsh", "dash", "ash", "ksh", "mksh", "fish"})
_SHELL_LONG_OPTIONS_WITH_VALUE = ("--rcfile", "--init-file")
_DECLARATIONS = frozenset({"export", "declare", "typeset", "readonly", "local"})
_ECHO_FLAGS = re.compile(r"-[neE]+")
_PRINTF_SPEC = re.compile(r"%(?:%|[+-0 #]*\d*(?:\.\d+)?[a-zA-Z])")
_SSH_OPTIONS = OptionSyntax("BbcDEeFIiJLlmOopQRSWw")
_FIND_FILTERS = frozenset(
    [
        *("-name", "-iname", "-path", "-ipath", "-regex", "-type"),
        *("-mtime", "-mmin", "-newer", "-size", "-empty", "-perm"),
    ]
)
_FIND_EXEC = frozenset({"-exec", "-execdir", "-ok", "-okdir"})


def analyze(text: str, context: Context, walk: Walk) -> None:
    """Judge every simple command in `text`, appending violations to `walk.violations`."""
    if walk.depth > MAX_DEPTH or not walk.budget.spend(len(text)):
        return
    if walk.dialect in ("powershell", "cmd"):
        _analyze_commands(windows.windows_commands(text, walk.environment, walk.dialect), context, walk)
        return
    _analyze_commands(simple_commands(text, walk.environment), context, walk)
    extra = windows.extra_dialect(text, walk.cwd)
    if extra is not None:
        analyze(text, context, replace(walk.fork(), dialect=extra))


def _analyze_commands(commands: Iterable[SimpleCommand], context: Context, walk: Walk) -> None:
    previous: SimpleCommand | None = None
    for command in commands:
        input_text = _input_text(command, previous, walk)
        for inner in command.substitutions:
            sub_walk = replace(walk.fork(), input_text=input_text) if not command.words else walk.fork()
            analyze(inner, context, sub_walk)
        _judge_redirects(command, context, walk)
        for word in command.words:
            _add(walk, checks.credential_violation(word, context, walk.cwd))
        previous_words = strip_prefixes(previous.words) if previous else []
        _judge_words(
            command.words,
            input_text,
            context,
            walk,
            piped=command.piped,
            substitutions=command.substitutions,
            previous_words=previous_words,
        )
        previous = command


def _add(walk: Walk, violation: Violation | None) -> None:
    if violation:
        walk.violations.append(violation)


def _judge_redirects(command: SimpleCommand, context: Context, walk: Walk) -> None:
    for operator, target in command.redirects:
        if operator not in (">", "<"):
            continue
        if operator == ">":
            _add(walk, checks.write_violation(target, context, walk))
        if not walk.remote and checks.is_forbidden_lock(target, context, walk):
            _add(walk, context.violation(RULE_RESOURCE, target, f"opening {target} touches a shared lock"))
        _add(walk, checks.credential_violation(target, context, walk.cwd))


def _input_text(command: SimpleCommand, previous: SimpleCommand | None, walk: Walk) -> str | None:
    if command.input_text is not None:
        return command.input_text
    if command.piped:
        printed = strip_prefixes(previous.words) if previous else []
        return _printed_text(printed)
    return walk.input_text


def _printed_text(words: Sequence[str]) -> str | None:
    if not words:
        return None
    name = winpaths.command_name(words[0])
    if name == "echo":
        index = 1
        while index < len(words) and _ECHO_FLAGS.fullmatch(words[index]):
            index += 1
        return " ".join(words[index:])
    if name == "printf":
        return _printf_text(words[1:])
    return None


def _printf_text(args: Sequence[str]) -> str | None:
    index = 0
    if index < len(args) and args[index] == "-v":
        return None
    if index < len(args) and args[index] == "--":
        index += 1
    if index >= len(args):
        return None
    fmt, values = args[index].replace("\\n", "\n"), iter(args[index + 1 :])
    return _PRINTF_SPEC.sub(lambda m: "%" if m.group() == "%%" else next(values, ""), fmt)


def _apply_layers(
    layers: Sequence[tuple[str, ...]],
    chdirs: Sequence[str | None],
    context: Context,
    walk: Walk,
) -> Walk:
    current = walk
    for layer, chdir in zip(layers, chdirs, strict=True):
        _apply_rules(winpaths.command_name(layer[0]), layer[1:], context, current)
        if chdir is not None:
            current = current.fork()
            current.change_directory(change_directory(current.cwd, chdir))
    return current


def _judge_words(
    words: Sequence[str],
    input_text: str | None,
    context: Context,
    walk: Walk,
    *,
    piped: bool = False,
    substitutions: Sequence[str] = (),
    previous_words: Sequence[str] = (),
) -> None:
    assigned = windows.ps_assignment(words)
    if assigned is not None:
        walk.environment[assigned[0]] = assigned[1]
        return
    unwrapped = unwrap(words)
    if not unwrapped.layers:
        _remember_assignments(words, walk)
        return
    current_walk = _apply_layers(unwrapped.layers, unwrapped.layer_chdirs, context, walk)
    child = replace(current_walk.fork(), input_text=input_text)
    if unwrapped.script is not None:
        analyze(unwrapped.script, context, child)
        return
    name, args = winpaths.command_name(unwrapped.layers[-1][0]), unwrapped.layers[-1][1:]
    _add(
        current_walk,
        windows.process_violation(
            name,
            args,
            piped=piped,
            substitutions=substitutions,
            previous_words=previous_words,
            context=context,
        ),
    )
    if _judge_windows_command(name, args, input_text, context, current_walk, walk):
        return
    _judge_posix_command(name, args, input_text, context, current_walk, walk)


def _judge_windows_command(
    name: str,
    args: Sequence[str],
    input_text: str | None,
    context: Context,
    current_walk: Walk,
    walk: Walk,
) -> bool:
    child = replace(current_walk.fork(), input_text=input_text)
    if name in windows.POWERSHELL_NAMES:
        script, working_dir = windows.powershell_script(args, input_text)
        ps_walk = replace(child, dialect="powershell")
        if working_dir is not None:
            ps_walk.change_directory(change_directory(ps_walk.cwd, working_dir))
        analyze(script or "", context, ps_walk)
        return True
    if name in windows.CMD_NAMES:
        analyze(windows.cmd_script(args) or "", context, replace(child, dialect="cmd"))
        return True
    if name in windows.PS_EXECUTORS:
        body = " ".join(args) or (input_text or "")
        _run_same_shell(body, context, current_walk, walk, dialect="powershell")
        return True
    return False


def _judge_posix_command(
    name: str,
    args: Sequence[str],
    input_text: str | None,
    context: Context,
    current_walk: Walk,
    walk: Walk,
) -> None:
    child = replace(current_walk.fork(), input_text=input_text)
    if name in _SHELLS:
        analyze(_shell_script(args, input_text) or "", context, child)
    elif name == "eval":
        eval_args = args[1:] if args[:1] == ("--",) else args
        _run_same_shell(" ".join(eval_args), context, current_walk, walk)
    elif name == "trap":
        analyze(_trap_action(args), context, child)
    elif name == "ssh":
        analyze(_remote_script(args, input_text) or "", context, replace(child, cwd=None, remote=True))
    elif name == "find":
        _judge_find(args, context, current_walk)
    elif current_walk is walk:
        _follow_shell_state(name, args, walk)


def _run_same_shell(
    script: str, context: Context, current_walk: Walk, walk: Walk, *, dialect: str | None = None
) -> None:
    same_shell = replace(current_walk, depth=current_walk.depth + 1, dialect=dialect or current_walk.dialect)
    analyze(script, context, same_shell)
    if current_walk is walk:
        walk.cwd = same_shell.cwd


def _trap_action(args: Sequence[str]) -> str:
    index = 0
    while index < len(args) and is_option(args[index]):
        word = args[index]
        index += 1
        if word == "--":
            break
        if "l" in word[1:] or "p" in word[1:]:
            return ""
    return args[index] if index < len(args) else ""


def _follow_shell_state(name: str, args: Sequence[str], walk: Walk) -> None:
    """Keep the directory and the variables of the walk as the shell itself would after this command."""
    if name in ("cd", "chdir", "pushd", "set-location", "sl", "push-location"):
        walk.change_directory(_next_directory(args, walk))
    elif name in ("popd", "pop-location"):
        walk.change_directory(None)
    elif name in _DECLARATIONS or (name == "set" and walk.dialect == "cmd"):
        _remember_assignments(args, walk)
    elif name in ("for", "select", "read", "unset"):
        walk.environment.update(dict.fromkeys(args[:1] if name in ("for", "select") else args, UNKNOWN))


def _remember_assignments(words: Sequence[str], walk: Walk) -> None:
    for word in words:
        match = ASSIGNMENT.match(word)
        if match is None or match.group(2):
            continue
        name, value = match.group(1), word[match.end() :]
        before = walk.environment.get(name, UNKNOWN) if match.group(3) else ""
        walk.environment[name] = before + value


def _shell_script(args: Sequence[str], input_text: str | None) -> str | None:
    """Return what a shell runs: the text after `-c`, or its standard input when no script file is named."""
    index, has_inline_script, reads_input = 0, False, False
    while index < len(args) and (
        is_option(args[index]) or args[index] in ("-", "+") or args[index][:1] == "+"
    ):
        word = args[index]
        index += 1
        if word in ("-", "--"):
            break
        if word.startswith("--"):
            index += word in _SHELL_LONG_OPTIONS_WITH_VALUE
            continue
        has_inline_script |= word[0] == "-" and "c" in word
        reads_input |= word[0] == "-" and "s" in word
        index += word.count("o") + word.count("O")
    operand = args[index] if index < len(args) else None
    if has_inline_script:
        return operand
    return input_text if operand is None or reads_input else None


def _remote_script(args: Sequence[str], input_text: str | None) -> str | None:
    """Return what `ssh` runs on the host: the words after it, or standard input when there are none."""
    index, host_seen = 0, False
    while index < len(args):
        if args[index] == "--":
            index += 1
            if host_seen:
                break
        elif is_option(args[index]):
            index += read_option(args, index, _SSH_OPTIONS).words
        elif host_seen:
            break
        else:
            host_seen = True
            index += 1
    return " ".join(args[index:]) or input_text


def _next_directory(args: Sequence[str], walk: Walk) -> str | None:
    if list(args[-1:]) == ["-"]:
        return None
    targets = [arg for arg in args if not arg.startswith("-") and arg.casefold() != "/d"] or [
        walk.environment.get("HOME") or walk.environment.get("USERPROFILE", UNKNOWN)
    ]
    return change_directory(walk.cwd, targets[0])


def _apply_rules(name: str, args: Sequence[str], context: Context, walk: Walk) -> None:
    _add(walk, checks.process_violation(name, args, context))
    if not walk.remote:
        _add(walk, checks.resource_violation(name, args, context, walk))
    if name == "git":
        _add(walk, gitcheck.git_violation(args, context, walk))
    for path in written_paths(name, args):
        _add(walk, checks.write_violation(path, context, walk))
    if walk.remote:
        return
    _add(walk, windows.removal_command_violation(name, args, context))
    for path in removed_paths(name, args):
        _add(walk, checks.removal_violation(path, context, walk))
        _add(walk, checks.protected_file_violation(path, context, walk))


def _judge_find(args: Sequence[str], context: Context, walk: Walk) -> None:
    """Judge the start paths of a `find` that deletes, and every command it runs; one that only lists is fine."""
    rest = list(args)
    follows_links = False
    while rest and (rest[0] in ("-H", "-L", "-P", "-D") or rest[0].startswith("-O")):
        if rest[0] in ("-H", "-L"):
            follows_links = True
        elif rest[0] == "-P":
            follows_links = False
        rest = rest[2 if rest[0] == "-D" else 1 :]
    deletes = "-delete" in rest
    for index, word in enumerate(rest):
        if word not in _FIND_EXEC:
            continue
        program = _until_terminator(rest[index + 1 :])
        _judge_words(program, None, context, walk.fork())
        layers = unwrap(program).layers
        deletes |= bool(layers) and is_remover(winpaths.command_name(layers[-1][0]))
    if walk.remote or not deletes:
        return
    check = (
        checks.filtered_removal_violation
        if any(word in _FIND_FILTERS for word in rest)
        else checks.removal_violation
    )
    stop = next((i for i, word in enumerate(rest) if word[:1] in ("-", "!", "(")), len(rest))
    for path in rest[:stop] or ["."]:
        _add(walk, check(path, context, walk, follow_target=follows_links))


def _until_terminator(words: Sequence[str]) -> list[str]:
    """Return the command of an `-exec`, with the file it will receive marked as unknown."""
    end = next((index for index, word in enumerate(words) if word in (";", "+")), len(words))
    return [word.replace("{}", UNKNOWN) for word in words[:end]]
