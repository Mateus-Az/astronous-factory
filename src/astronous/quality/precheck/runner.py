"""Runs every rule over one worktree and decides the verdict. The rules themselves stay pure."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from astronous.common.clock import Clock
from astronous.quality.precheck import areas, conflicts, guards, layout, licenses, registry, selection
from astronous.quality.precheck.changes import (
    Changes,
    Listing,
    list_changes,
    load_changes,
    load_tree,
)
from astronous.quality.precheck.config import Config
from astronous.quality.precheck.context import Context
from astronous.quality.precheck.git import Git, RepositoryError
from astronous.quality.precheck.model import Check, Outcome, Request, State, Verdict
from astronous.quality.precheck.report import summarize
from astronous.quality.precheck.stamp import compute_stamp
from astronous.quality.precheck.text import printable

RULES: tuple[Callable[[Context], list[Check]], ...] = (
    registry.check,
    layout.check,
    selection.check,
    licenses.check,
    conflicts.check,
    guards.check,
    areas.check,
)


@dataclass(frozen=True)
class Snapshot:
    """Where the worktree stood when the check began. `base` and `listing` are absent in a full check."""

    head: str
    base: str | None
    merge_base: str
    dirty: tuple[str, ...]
    listing: Listing | None
    stamp: str


def choose_base(git: Git, requested: str | None, candidates: tuple[str, ...]) -> str:
    """Return the ref to compare with: the requested one, or the first configured candidate that exists."""
    if requested:
        if not git.has_commit(requested):
            raise RepositoryError(
                f"base ref {requested!r} does not exist in {git.root}; pass --base with a ref that does"
            )
        return requested
    for candidate in candidates:
        if git.has_commit(candidate):
            return candidate
    raise RepositoryError(
        f"no base ref found among {list(candidates)}; pass --base with the ref to compare with"
    )


def inspect(git: Git, config: Config, requested_base: str | None) -> Snapshot:
    """List and stamp what differs from the base."""
    head = git.head()
    base = choose_base(git, requested_base, config.base_candidates)
    merge_base = git.merge_base(base)
    dirty = tuple(git.dirty_paths())
    listing = list_changes(git, config.limits, merge_base)
    stamp = compute_stamp(git.root, head, merge_base, [*listing.status, *dirty])
    return Snapshot(head, base, merge_base, dirty, listing, stamp)


def inspect_tree(git: Git) -> Snapshot:
    """Stamp the whole tree: its commit and whatever is not committed."""
    head, dirty = git.head(), tuple(git.dirty_paths())
    return Snapshot(head, None, "", dirty, None, compute_stamp(git.root, head, "", dirty))


def decide(snapshot: Snapshot, changes: Changes, config: Config, request: Request) -> Verdict:
    """Run every rule and fold the checks into a verdict."""
    tests = None if request.tests is None else frozenset(request.tests)
    context = Context(changes, config, tests, request.areas)
    checks = tuple(check for rule in RULES for check in rule(context))
    rejected = any(check.state is State.REJECTED for check in checks)
    return Verdict(
        outcome=Outcome.REJECTED if rejected else Outcome.APPROVED,
        summary=summarize(checks),
        head=snapshot.head,
        base=snapshot.base,
        clean_tree=not snapshot.dirty,
        changed_files=len(snapshot.listing.status) if snapshot.listing else 0,
        tests_checked=request.tests is not None,
        checks=checks,
        required_tests=tuple(sorted({test for check in checks for test in check.required_tests})),
        stamp=snapshot.stamp,
    )


def run(request: Request, config: Config, clock: Clock) -> Verdict:
    """Check one worktree. A git failure becomes an `error` verdict, never a pass and never a rejection."""
    started = clock()
    try:
        verdict = _check(request, config)
    except RepositoryError as error:
        verdict = Verdict(Outcome.ERROR, printable(str(error)))
    return replace(verdict, duration_s=round(max(0.0, clock() - started), 2))


def _check(request: Request, config: Config) -> Verdict:
    git = Git(Path(request.worktree), config.limits.git_timeout_s)
    # The stamp comes before the content is read: a file edited from here on leaves a stale verdict, not a wrong one.
    snapshot = inspect_tree(git) if request.full else inspect(git, config, request.base)
    if snapshot.listing is None:
        changes = load_tree(git, config.limits)
    else:
        changes = load_changes(git, config.limits, snapshot.merge_base, snapshot.listing)
    return decide(snapshot, changes, config, request)


def is_current(stored: dict[str, Any], worktree: Path, config: Config) -> bool:
    """Tell whether a stored verdict still describes the worktree: same commit, same files, same content."""
    git = Git(worktree, config.limits.git_timeout_s)
    base = stored.get("base")
    snapshot = inspect_tree(git) if base is None else inspect(git, config, base)
    return snapshot.stamp == stored.get("stamp")
