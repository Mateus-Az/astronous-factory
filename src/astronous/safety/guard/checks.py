"""One check per rule. Each returns the violation it finds, or `None`, and never changes anything."""

from __future__ import annotations

import fnmatch
import posixpath
import re
from collections.abc import Sequence

from astronous.safety.guard.context import Context, Walk, candidates, is_inside
from astronous.safety.guard.model import (
    RULE_CREDENTIAL,
    RULE_PROCESS,
    RULE_REMOVAL,
    RULE_RESOURCE,
    RULE_WRITE,
    Violation,
)
from astronous.safety.guard.shell import UNKNOWN

_NOT_A_PATH = re.compile(r"[|^\\]")
_NULL_DEVICES = ("/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty")
_FULL_MATCH_FLAG = re.compile(r"-[0-9A-Za-z]*f[0-9A-Za-z]*")


def credential_violation(word: str, context: Context) -> Violation | None:
    """Flag a word that names a credential file; a word that is a search pattern or a template is let through."""
    policy = context.policy
    for value in (word, word.split("=", 1)[-1]):
        if UNKNOWN in value or not value or value[0] == "!" or _NOT_A_PATH.search(value):
            continue
        name = posixpath.basename(value.rstrip("/"))
        rooted = "/" + value.lstrip("/")
        if any(fnmatch.fnmatchcase(name, pattern) for pattern in policy.allowed_templates):
            continue
        if any(
            fnmatch.fnmatchcase(name, pattern) or fnmatch.fnmatchcase(rooted, pattern)
            for pattern in policy.blocked_credentials
        ):
            return context.violation(
                RULE_CREDENTIAL, name, f"{name} is a credential file; reading or quoting it is forbidden"
            )
    return None


def process_violation(name: str, args: Sequence[str], context: Context) -> Violation | None:
    """Flag commands that can hit processes the agent did not start."""
    if name in ("pkill", "pgrep") and any(_is_full_match_flag(arg) for arg in args):
        return context.violation(
            RULE_PROCESS,
            f"{name} -f",
            f"{name} -f matches whole command lines and can hit another agent's or a person's process",
        )
    if name == "killall" or (name == "kill" and _is_mass_kill(args)):
        return context.violation(
            RULE_PROCESS, name, f"{name} on many processes reaches ones that are not yours"
        )
    return _blocked_command_violation(name, args, context, RULE_PROCESS)


def resource_violation(name: str, args: Sequence[str], context: Context) -> Violation | None:
    """Flag direct use of shared locks and of commands the policy reserves for a helper. Local only."""
    if name == "flock" and any(is_forbidden_lock(arg, context) for arg in args):
        return context.violation(
            RULE_RESOURCE, "flock", "locking a shared lock by hand can deadlock the helper that owns it"
        )
    return _blocked_command_violation(name, args, context, RULE_RESOURCE)


def is_forbidden_lock(path: str, context: Context) -> bool:
    return any(fnmatch.fnmatchcase(path, pattern) for pattern in context.policy.forbidden_locks)


def removal_violation(path: str, context: Context, walk: Walk) -> Violation | None:
    """Flag deleting `path` when it is the root, a home, a protected worktree or outside the scope.

    The scope's own root cannot be deleted, only what is inside it.
    """
    return _removal(path, context, walk.cwd, root_itself_counts=False)


def filtered_removal_violation(path: str, context: Context, walk: Walk) -> Violation | None:
    """Like `removal_violation`, for a `find` whose tests pick what to delete: starting at the scope root is fine."""
    return _removal(path, context, walk.cwd, root_itself_counts=True)


def clean_violation(directory: str, context: Context) -> Violation | None:
    """Flag a `git clean` whose directory is outside the scope; running it at the scope's root is fine."""
    return _removal(directory, context, None, root_itself_counts=True)


def write_violation(path: str, context: Context, walk: Walk) -> Violation | None:
    """Flag writing a protected file, or any file outside the scope. Remote hosts are not judged."""
    if not path or path in _NULL_DEVICES or path.startswith("/dev/fd/") or walk.remote:
        return None
    forms = candidates(path, walk.cwd, context.resolve_real)
    protected = context.policy.protected_paths
    if any(fnmatch.fnmatchcase(form, pattern) for form in forms for pattern in protected):
        return context.violation(
            RULE_WRITE, forms[0], f"{forms[0]} is a protected file (governance, factory or generated state)"
        )
    if (
        forms
        and context.roots
        and not all(is_inside(form, context.roots, root_itself_counts=True) for form in forms)
    ):
        return context.violation(RULE_WRITE, forms[0], f"writing {forms[0]} is outside the task's scope")
    return None


def _removal(path: str, context: Context, cwd: str | None, *, root_itself_counts: bool) -> Violation | None:
    if not path:
        return None
    for form in candidates(path, cwd, context.resolve_real)[:2]:
        base = (form[:-2] or "/") if form.endswith("/*") else form
        if base == "/" or base in context.homes or in_protected_worktree(form, context):
            return _out_of_scope(form, context)
        if context.roots and not is_inside(form, context.roots, root_itself_counts=root_itself_counts):
            return _out_of_scope(form, context)
    return None


def in_protected_worktree(path: str, context: Context) -> bool:
    return any(
        fnmatch.fnmatchcase(part, pattern)
        for part in path.split("/")
        for pattern in context.policy.protected_worktrees
    )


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
        if blocked.rule != rule or blocked.command != name:
            continue
        if not blocked.arguments or any(arg in blocked.arguments for arg in args):
            return context.violation(rule, name, blocked.reason)
    return None


def _is_full_match_flag(arg: str) -> bool:
    return arg == "--full" or _FULL_MATCH_FLAG.fullmatch(arg) is not None


def _is_mass_kill(args: Sequence[str]) -> bool:
    return "0" in args or "-1" in args[1:] or list(args) == ["-1"]
