"""One check per rule. Each returns the violation it finds, or `None`, and never changes anything."""

from __future__ import annotations

import fnmatch
import posixpath
import re
from collections.abc import Sequence
from functools import lru_cache

from astronous.safety.guard import winpaths
from astronous.safety.guard.context import Context, Walk, candidates, is_inside, lies_outside, matches
from astronous.safety.guard.model import (
    RULE_CREDENTIAL,
    RULE_PROCESS,
    RULE_REMOVAL,
    RULE_RESOURCE,
    RULE_WRITE,
    Violation,
)
from astronous.safety.guard.policy import Policy
from astronous.safety.guard.shell import UNKNOWN

_NOT_A_PATH = re.compile(r"[|^]")
_BLANK = re.compile(r"\s")
_PIECE_SEPARATORS = re.compile(r"[:,@;]")
_GLOB_START = re.compile(r"[*?\[]")
_GROUP_OR_EVERYONE = re.compile(r"-\d+")
_NULL_DEVICES = ("/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty")
_FULL_MATCH_FLAG = re.compile(r"-[0-9A-Za-z]*f[0-9A-Za-z]*")


def credential_violation(word: str, context: Context, cwd: str | None = None) -> Violation | None:
    """Flag a word that names a credential file; a word that is a search pattern or a template is let through.

    A file may be named inside a word: `key=file`, `host:file`, `name=@file`. Symbolic links are followed.
    """
    for value in dict.fromkeys(_possible_files(word)):
        if not value or value[0] == "!" or value.startswith("\\.") or _NOT_A_PATH.search(value):
            continue
        for form in dict.fromkeys((value, *candidates(value, cwd, context.resolve_real)[1:])):
            name = winpaths.basename(form)
            if _names_a_credential(name, form, cwd, context.policy):
                shown = name.replace(UNKNOWN, "?")
                return context.violation(
                    RULE_CREDENTIAL,
                    shown,
                    f"{shown} is a credential file; reading or quoting it is forbidden",
                )
    return None


def _possible_files(word: str) -> list[str]:
    after_key = word.split("=", 1)[-1]
    if _BLANK.search(word):
        return [word, after_key]
    pieces = _PIECE_SEPARATORS.split(after_key)
    return [word, after_key, *pieces, *(piece.rsplit("=", 1)[-1] for piece in pieces)]


def _names_a_credential(name: str, value: str, cwd: str | None, policy: Policy) -> bool:
    if matches(name.casefold(), _case_blind(policy.allowed_templates)):
        return False
    slashed = winpaths.to_slashes(value)
    rooted = posixpath.normpath("/" + slashed.lstrip("/"))
    located = winpaths.normalize(winpaths.join(cwd or "/", slashed))
    blocked = _case_blind(policy.blocked_credentials)
    if any(matches(form.casefold(), blocked) for form in (name, rooted, located)):
        return True
    # A shell only matches a hidden file by a pattern that spells its dot, so `.en*` is meant for one.
    spelled = _GLOB_START.split(name, maxsplit=1)[0]
    is_hidden_glob = spelled != name and spelled.startswith(".") and len(spelled) > 1
    return is_hidden_glob and any(fnmatch.fnmatchcase(item, name) for item in policy.blocked_credentials)


@lru_cache(maxsize=16)
def _case_blind(patterns: tuple[str, ...]) -> tuple[str, ...]:
    """Compare without regard to case: some file systems open `.ENV` as `.env`."""
    return tuple(pattern.casefold() for pattern in patterns)


def process_violation(name: str, args: Sequence[str], context: Context) -> Violation | None:
    """Flag commands that can hit processes the agent did not start."""
    if name in ("pkill", "pgrep") and any(_is_full_match_flag(arg) for arg in args):
        return context.violation(
            RULE_PROCESS,
            f"{name} -f",
            f"{name} -f matches whole command lines and can hit another agent's or a person's process",
        )
    if name in ("killall", "killall5") or (name == "kill" and _is_mass_kill(args)):
        return context.violation(
            RULE_PROCESS, name, f"{name} on many processes reaches ones that are not yours"
        )
    return _blocked_command_violation(name, args, context, RULE_PROCESS)


def resource_violation(name: str, args: Sequence[str], context: Context, walk: Walk) -> Violation | None:
    """Flag direct use of shared locks and of commands the policy reserves for a helper. Local only."""
    if name == "flock" and any(is_forbidden_lock(arg, context, walk) for arg in args):
        return context.violation(
            RULE_RESOURCE, "flock", "locking a shared lock by hand can deadlock the helper that owns it"
        )
    return _blocked_command_violation(name, args, context, RULE_RESOURCE)


def is_forbidden_lock(path: str, context: Context, walk: Walk) -> bool:
    patterns = context.policy.forbidden_locks
    if not patterns:
        return False
    forms = [path, *candidates(path, walk.cwd, context.resolve_real)]
    return any(_matches_path(form, patterns) for form in forms)


def removal_violation(
    path: str, context: Context, walk: Walk, *, follow_target: bool = False
) -> Violation | None:
    """Flag deleting `path` when it is the root, a home, a protected worktree or outside the scope.

    The scope's own root cannot be deleted, only what is inside it.
    """
    return _removal(path, context, walk.cwd, root_itself_counts=False, follow_target=follow_target)


def filtered_removal_violation(
    path: str, context: Context, walk: Walk, *, follow_target: bool = False
) -> Violation | None:
    """Like `removal_violation`, for a `find` whose tests pick what to delete: starting at the scope root is fine."""
    return _removal(path, context, walk.cwd, root_itself_counts=True, follow_target=follow_target)


def clean_violation(directory: str, context: Context) -> Violation | None:
    """Flag a `git clean` whose directory is outside the scope; running it at the scope's root is fine."""
    return _removal(directory, context, None, root_itself_counts=True, follow_target=True)


def write_violation(path: str, context: Context, walk: Walk) -> Violation | None:
    """Flag writing a protected file, or any file outside the scope. Remote hosts are not judged."""
    if not path or path in _NULL_DEVICES or path.startswith("/dev/fd/") or walk.remote:
        return None
    protected = protected_file_violation(path, context, walk)
    if protected:
        return protected
    forms = candidates(path, walk.cwd, context.resolve_real)
    if any(context.roots and not is_inside(form, context.roots, root_itself_counts=True) for form in forms):
        return context.violation(RULE_WRITE, forms[0], f"writing {forms[0]} is outside the task's scope")
    if not forms and lies_outside(path, walk.cwd, context):
        shown = path.replace(UNKNOWN, "?")
        return context.violation(RULE_WRITE, shown, f"writing {shown} is outside the task's scope")
    return None


def protected_file_violation(path: str, context: Context, walk: Walk) -> Violation | None:
    """Flag a file that no task may change or remove; its name is enough when its folder is not known."""
    forms = candidates(path, walk.cwd, context.resolve_real) or [
        posixpath.join("/", winpaths.to_slashes(path).lstrip("/"))
    ]
    if not any(_matches_protected(form, context.policy.protected_paths) for form in forms):
        return None
    shown = forms[0].replace(UNKNOWN, "?")
    return context.violation(
        RULE_WRITE, shown, f"{shown} is a protected file (governance, factory or generated state)"
    )


def _matches_protected(form: str, patterns: tuple[str, ...]) -> bool:
    if matches(form, patterns):
        return True
    return winpaths.is_case_insensitive(form) and matches(form.casefold(), _case_blind(patterns))


def _removal(
    path: str,
    context: Context,
    cwd: str | None,
    *,
    root_itself_counts: bool,
    follow_target: bool = False,
) -> Violation | None:
    if not path:
        return None
    forms = candidates(path, cwd, context.resolve_real)
    for form in forms if follow_target else forms[:2]:
        base = (form[:-2] or "/") if form.endswith("/*") else form
        if len(base) == 2 and base[1] == ":":
            base = f"{base}/"
        if winpaths.is_root(base) or _is_home(base, context.homes) or in_protected_worktree(form, context):
            return _out_of_scope(form, context)
        if context.roots and not is_inside(form, context.roots, root_itself_counts=root_itself_counts):
            return _out_of_scope(form, context)
    if UNKNOWN in path and lies_outside(path, cwd, context):
        return _out_of_scope(path.replace(UNKNOWN, "?"), context)
    return None


def _is_home(path: str, homes: frozenset[str]) -> bool:
    if path in homes:
        return True
    if not winpaths.is_case_insensitive(path):
        return False
    folded = path.casefold()
    return any(home.casefold() == folded for home in homes)


def in_protected_worktree(path: str, context: Context) -> bool:
    patterns = context.policy.protected_worktrees
    if winpaths.is_case_insensitive(path):
        path, patterns = path.casefold(), _case_blind(patterns)
    return any(matches(part, patterns) for part in winpaths.to_slashes(path).split("/"))


def _matches_path(path: str, patterns: tuple[str, ...]) -> bool:
    if winpaths.is_case_insensitive(path):
        return matches(path.casefold(), _case_blind(patterns))
    return matches(path, patterns)


def _out_of_scope(path: str, context: Context) -> Violation:
    return context.violation(
        RULE_REMOVAL,
        path,
        f"removing {path} leaves the task's scope (worktree, delivery, temporary folders) or hits its root",
    )


def _blocked_command_violation(
    name: str, args: Sequence[str], context: Context, rule: str
) -> Violation | None:
    for blocked in context.policy.blocked_commands:
        if blocked.rule != rule or blocked.command.casefold() != name:
            continue
        if not blocked.arguments or any(arg in blocked.arguments for arg in args):
            return context.violation(rule, name, blocked.reason)
    return None


def _is_full_match_flag(arg: str) -> bool:
    is_long_form = len(arg) > len("--") and "--full".startswith(arg)
    return is_long_form or _FULL_MATCH_FLAG.fullmatch(arg) is not None


def _is_mass_kill(args: Sequence[str]) -> bool:
    """Tell whether a target of `kill` is a process group (`0` or `-123`) or every process (`-1`)."""
    if list(args) == ["-1"]:
        return True
    first = args[0] if args else ""
    signal_words = 2 if first in ("-s", "-n") else int(first.startswith("-"))
    return any(arg == "0" or _GROUP_OR_EVERYONE.fullmatch(arg) is not None for arg in args[signal_words:])
