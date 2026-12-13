"""Runs every rule over one worktree and decides the verdict. The rules themselves stay pure."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from astronous.common.clock import Clock
from astronous.quality.precheck import conflicts, guards, layout, licenses, registry, selection
from astronous.quality.precheck.changes import Changes, load_changes
from astronous.quality.precheck.config import Config
from astronous.quality.precheck.context import Context
from astronous.quality.precheck.git import Git, RepositoryError
from astronous.quality.precheck.model import Check, Outcome, Request, State, Verdict
from astronous.quality.precheck.report import summarize
from astronous.quality.precheck.stamp import compute_stamp

RULES: tuple[Callable[[Context], list[Check]], ...] = (
    registry.check,
    layout.check,
    selection.check,
    licenses.check,
    conflicts.check,
    guards.check,
)


@dataclass(frozen=True)
class Snapshot:
    """The repository as it was inspected: what to compare against and what differs."""

    head: str
    base: str | None
    merge_base: str | None
    dirty: tuple[str, ...]
    changes: Changes


def choose_base(git: Git, requested: str | None, candidates: tuple[str, ...]) -> str:
    """Return the ref to compare with: the requested one, or the first configured candidate that exists."""
    if requested:
        git.resolve(requested)
        return requested
    for candidate in candidates:
        if git.succeeds("rev-parse", "--verify", "-q", f"{candidate}^{{commit}}"):
            return candidate
    raise RepositoryError(
        f"no base ref found among {list(candidates)}; pass --base with the ref to compare with"
    )


def inspect(git: Git, config: Config, base: str | None, full: bool) -> Snapshot:
    """Read the repository once: head, merge base, uncommitted files and the change itself."""
    head = git.head()
    dirty = tuple(git.dirty_paths())
    if full:
        return Snapshot(head, None, None, dirty, load_changes(git, config.limits, None))
    ref = choose_base(git, base, config.base_candidates)
    merge_base = git.merge_base(ref)
    return Snapshot(head, ref, merge_base, dirty, load_changes(git, config.limits, merge_base))


def stamp_of(snapshot: Snapshot, root: Path) -> str:
    compared = snapshot.changes.status if snapshot.changes.compares_to_base else {}
    return compute_stamp(root, snapshot.head, snapshot.merge_base or "", [*compared, *snapshot.dirty])


def decide(snapshot: Snapshot, config: Config, requested: tuple[str, ...] | None) -> Verdict:
    """Run every rule and fold the checks into a verdict."""
    tests = None if requested is None else frozenset(requested)
    context = Context(snapshot.changes, config, tests)
    checks = tuple(check for rule in RULES for check in rule(context))
    rejected = any(check.state is State.REJECTED for check in checks)
    return Verdict(
        outcome=Outcome.REJECTED if rejected else Outcome.APPROVED,
        summary=summarize(checks),
        head=snapshot.head,
        base=snapshot.base,
        clean_tree=not snapshot.dirty,
        changed_files=len(snapshot.changes.status) if snapshot.changes.compares_to_base else 0,
        tests_checked=requested is not None,
        checks=checks,
        required_tests=tuple(sorted({test for check in checks for test in check.required_tests})),
    )


def run(request: Request, config: Config, clock: Clock) -> Verdict:
    """Check one worktree. A git failure becomes an `error` verdict, never a pass and never a rejection."""
    started = clock()
    root = Path(request.worktree).resolve()
    try:
        git = Git(root)
        snapshot = inspect(git, config, request.base, request.full)
        verdict = decide(snapshot, config, request.tests)
        return _timed(_stamped(verdict, stamp_of(snapshot, root)), clock() - started)
    except RepositoryError as error:
        return _timed(Verdict(Outcome.ERROR, str(error)), clock() - started)


def _stamped(verdict: Verdict, stamp: str) -> Verdict:
    return replace(verdict, stamp=stamp)


def _timed(verdict: Verdict, seconds: float) -> Verdict:
    return replace(verdict, duration_s=round(seconds, 2))


def is_current(stored: dict[str, Any], worktree: Path, config: Config) -> bool:
    """Tell whether a stored verdict still describes the worktree: same commit, same files, same content."""
    root = worktree.resolve()
    snapshot = inspect(Git(root), config, stored.get("base"), full=stored.get("base") is None)
    return stamp_of(snapshot, root) == stored.get("stamp")
