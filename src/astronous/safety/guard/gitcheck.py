"""Git rules: no push to a protected branch, no force push outside the task's branch, no `stash`, no changes in a
protected worktree. It reads the command line only; it never calls git."""

from __future__ import annotations

import fnmatch
import re
from collections.abc import Sequence
from dataclasses import replace

from astronous.safety.guard.checks import clean_violation, in_protected_worktree, removal_violation
from astronous.safety.guard.context import Context, Walk, change_directory
from astronous.safety.guard.model import RULE_GIT, Violation
from astronous.safety.guard.options import OptionSyntax, split_arguments
from astronous.safety.guard.shell import UNKNOWN

_CHANGING = frozenset(
    [
        *("add", "commit", "push", "pull", "merge", "rebase", "reset", "checkout", "switch", "restore"),
        *("clean", "stash", "cherry-pick", "revert", "am", "apply", "rm", "mv", "bisect"),
        *("read-tree", "checkout-index", "update-index", "update-ref", "filter-branch"),
    ]
)
_GLOBAL_OPTIONS_WITH_VALUE = (
    *("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env", "--attr-source"),
)
_PLACE_OPTIONS = ("--git-dir", "--work-tree")
_EVERY_BRANCH_OPTIONS = ("--all", "--branches", "--mirror")
_REWRITING_OPTIONS = ("--delete", "--prune")
_PUSH_OPTIONS_WITH_VALUE = ("-o", "--push-option", "--repo", "--receive-pack", "--exec")
_CLEAN_OPTIONS = OptionSyntax("e", valued_long=frozenset({"--exclude"}))
_SHORT_FLAGS = re.compile(r"-[0-9a-zA-Z]+")


def git_violation(args: Sequence[str], context: Context, walk: Walk) -> Violation | None:
    """Judge the arguments that follow the word `git`."""
    cwd, places, index = _read_global_options(args, walk.cwd)
    if index >= len(args):
        return None
    subcommand, rest = args[index], args[index + 1 :]
    protected = next((place for place in places if in_protected_worktree(place, context)), None)
    if subcommand in _CHANGING and protected:
        return context.violation(
            RULE_GIT, protected, f"git {subcommand} in {protected}: this worktree is read-only for agents"
        )
    if subcommand == "stash" and (rest[:1] or [""])[0] not in ("list", "show"):
        return context.violation(
            RULE_GIT, "stash", "git stash hides work another agent may need; commit on your own branch"
        )
    if subcommand == "clean" and cwd and not _is_dry_run(rest):
        return clean_violation(cwd, context)
    if subcommand == "worktree" and "".join(rest[:1]) == "remove":
        return _worktree_removal_violation(rest[1:], context, replace(walk, cwd=cwd))
    if subcommand == "push":
        return _push_violation(rest, context)
    return None


def _read_global_options(args: Sequence[str], cwd: str | None) -> tuple[str | None, list[str], int]:
    """Return the working directory, every folder the command acts on, and where the subcommand is."""
    places: list[str] = []
    index = 0
    while index < len(args) and args[index].startswith("-"):
        name, equals, value = args[index].partition("=")
        takes_next = not equals and name in _GLOBAL_OPTIONS_WITH_VALUE
        if takes_next:
            value = args[index + 1] if index + 1 < len(args) else ""
        if name == "-C":
            cwd = change_directory(cwd, value)
        elif name in _PLACE_OPTIONS:
            places.append(value)
        index += 2 if takes_next else 1
    return cwd, [cwd, *places] if cwd else places, index


def _worktree_removal_violation(rest: Sequence[str], context: Context, walk: Walk) -> Violation | None:
    removals = (
        removal_violation(path, context, walk) for path in split_arguments(rest, OptionSyntax()).operands
    )
    return next((violation for violation in removals if violation), None)


def _is_dry_run(rest: Sequence[str]) -> bool:
    dry = False
    for option in split_arguments(rest, _CLEAN_OPTIONS).options:
        if option.name == "--dry-run":
            dry = True
        elif option.name == "--no-dry-run":
            dry = False
        elif not option.name.startswith("--") and option.name != "-e" and "n" in option.name[1:]:
            dry = True
    return dry


def _push_violation(rest: Sequence[str], context: Context) -> Violation | None:
    flags, positionals = _split_push_arguments(rest)
    destinations = _push_destinations(positionals[1:], context.current_branch)
    protected = context.policy.protected_branches
    if any(_abbreviates(flag, _EVERY_BRANCH_OPTIONS) for flag in flags) or ":" in positionals[1:]:
        return _protected_push(context, "every branch")
    for destination in destinations:
        if any(fnmatch.fnmatchcase(branch, destination) for branch in protected):
            return _protected_push(context, destination)
    allowed = context.scope.allowed_branch
    forced = any(_rewrites_history(flag) for flag in flags) or any(
        item.startswith(("+", ":")) for item in positionals[1:]
    )
    if forced and (not destinations or not allowed or any(item != allowed for item in destinations)):
        return context.violation(
            RULE_GIT,
            ",".join(destinations) or "?",
            "a force push or a deletion outside the task's own branch changes history that is not yours",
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
        destination = current_branch if destination in ("HEAD", "@") else destination
        if destination and UNKNOWN not in destination:
            destinations.append(destination.removeprefix("refs/").removeprefix("heads/"))
    return destinations


def _rewrites_history(flag: str) -> bool:
    if flag.startswith("--"):
        return flag.startswith("--force") or _abbreviates(flag, _REWRITING_OPTIONS)
    if _SHORT_FLAGS.fullmatch(flag) is None:
        return False
    before_push_option = flag[1:].split("o", 1)[0]
    return "f" in before_push_option or "d" in before_push_option


def _abbreviates(flag: str, options: Sequence[str]) -> bool:
    """Git accepts any beginning of a long option that fits only one, such as `--mirr`."""
    return len(flag) > len("--x") and any(option.startswith(flag) for option in options)
