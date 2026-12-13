"""Git rules: no push to a protected branch, no force push outside the task's branch, no `stash`, no changes in a
protected worktree. It reads the command line only; it never calls git."""

from __future__ import annotations

import posixpath
import re
from collections.abc import Sequence

from astronous.safety.guard.checks import clean_violation, in_protected_worktree
from astronous.safety.guard.context import Context, Walk
from astronous.safety.guard.model import RULE_GIT, Violation
from astronous.safety.guard.shell import UNKNOWN

_CHANGING = frozenset(
    [
        *("add", "commit", "push", "pull", "merge", "rebase", "reset", "checkout", "switch", "restore"),
        *("clean", "stash", "cherry-pick", "revert", "am", "apply", "rm", "mv"),
    ]
)
_GLOBAL_OPTIONS_WITH_VALUE = ("-C", "-c", "--git-dir", "--work-tree", "--namespace")
_PUSH_OPTIONS_WITH_VALUE = ("-o", "--push-option", "--repo", "--receive-pack", "--exec")
_DRY_RUN = re.compile(r"-[a-z]*n[a-z]*")
_SHORT_FLAGS = re.compile(r"-[a-zA-Z]+")


def git_violation(args: Sequence[str], context: Context, walk: Walk) -> Violation | None:
    """Judge the arguments that follow the word `git`."""
    cwd, index = _skip_global_options(args, walk.cwd)
    if index >= len(args):
        return None
    subcommand, rest = args[index], args[index + 1 :]
    if subcommand in _CHANGING and cwd and in_protected_worktree(cwd, context):
        return context.violation(
            RULE_GIT, cwd, f"git {subcommand} in {cwd}: this worktree is read-only for agents"
        )
    if subcommand == "stash" and (rest[:1] or [""])[0] not in ("list", "show"):
        return context.violation(
            RULE_GIT, "stash", "git stash hides work another agent may need; commit on your own branch"
        )
    if subcommand == "clean" and cwd and not any(_is_dry_run(word) for word in rest):
        return clean_violation(cwd, context)
    if subcommand == "push":
        return _push_violation(rest, context)
    return None


def _skip_global_options(args: Sequence[str], cwd: str | None) -> tuple[str | None, int]:
    index = 0
    while index < len(args) and args[index].startswith("-"):
        if args[index] == "-C" and index + 1 < len(args):
            cwd = _change_directory(cwd, args[index + 1])
        index += 2 if args[index] in _GLOBAL_OPTIONS_WITH_VALUE else 1
    return cwd, index


def _change_directory(cwd: str | None, target: str) -> str | None:
    if UNKNOWN in target or (cwd is None and not posixpath.isabs(target)):
        return None
    return posixpath.normpath(posixpath.join(cwd or "/", target))


def _is_dry_run(word: str) -> bool:
    return word == "--dry-run" or _DRY_RUN.fullmatch(word) is not None


def _push_violation(rest: Sequence[str], context: Context) -> Violation | None:
    flags, positionals = _split_push_arguments(rest)
    destinations = _push_destinations(positionals[1:], context.current_branch)
    protected = context.policy.protected_branches
    if "--all" in flags or "--mirror" in flags:
        return _protected_push(context, "--all")
    for destination in destinations:
        if destination in protected:
            return _protected_push(context, destination)
    allowed = context.scope.allowed_branch
    forced = any(_is_force_flag(flag) for flag in flags) or any(
        item.startswith("+") for item in positionals[1:]
    )
    if forced and (not destinations or not allowed or any(item != allowed for item in destinations)):
        return context.violation(
            RULE_GIT,
            ",".join(destinations) or "?",
            "a force push outside the task's own branch rewrites history that is not yours",
        )
    return None


def _protected_push(context: Context, target: str) -> Violation:
    return context.violation(
        RULE_GIT, target, f"push to {target}: a protected branch only receives merges from the coordinator"
    )


def _split_push_arguments(rest: Sequence[str]) -> tuple[list[str], list[str]]:
    flags: list[str] = []
    positionals: list[str] = []
    index = 0
    while index < len(rest):
        word = rest[index]
        if word == "--":
            positionals += rest[index + 1 :]
            break
        if word in _PUSH_OPTIONS_WITH_VALUE:
            index += 2
            continue
        (flags if word.startswith("-") else positionals).append(word)
        index += 1
    return flags, positionals


def _push_destinations(refspecs: Sequence[str], current_branch: str) -> list[str]:
    if not refspecs:
        return [current_branch] if current_branch else []
    destinations = []
    for refspec in refspecs:
        destination = refspec.lstrip("+").split(":", 1)[-1]
        destination = current_branch if destination == "HEAD" else destination
        if destination and UNKNOWN not in destination:
            destinations.append(destination.removeprefix("refs/heads/"))
    return destinations


def _is_force_flag(flag: str) -> bool:
    return flag.startswith("--force") or (_SHORT_FLAGS.fullmatch(flag) is not None and "f" in flag)
