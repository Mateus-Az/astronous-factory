"""Jobs about a group of delivered commits: stack them, find the one that breaks, and advance the target branch."""

from dataclasses import replace
from pathlib import Path
from typing import Any

from astronous.adapters import Cause
from astronous.quality.merge_train import parse_settings
from astronous.quality.merge_train.bisection import choose_cuts, narrow, whole_stack
from astronous.quality.merge_train.git import Repository as StackRepository
from astronous.quality.merge_train.model import Batch, BatchState, Branch, Ejection, EjectionKind, Track
from astronous.quality.merge_train.stacking import Stacker
from astronous.quality.merge_train.store import Store
from astronous.worker.command_jobs import Check, failed_check, run_check
from astronous.worker.context import JobContext
from astronous.worker.git import attempt, git
from astronous.worker.model import Outcome, answered
from astronous.worker.workspace import retried

_HARMLESS = frozenset({EjectionKind.MERGED, EjectionKind.CONTAINED})
"""The work of such a branch is in the stack anyway."""


def assemble(context: JobContext) -> Outcome:
    """Stack the members on the base, one merge commit each, and push the result to a branch of this attempt."""
    batch = _stack(context)
    culprits = _refused(batch)
    if culprits:
        output = {
            "culprits": [item.id for item in culprits],
            "ejected": [_describe(item) for item in culprits],
            "reason": "; ".join(f"{item.id}: {item.reason}" for item in culprits),
        }
        return answered(Cause.EXIT, output)
    if context.job.steps:
        check = run_check(context, context.path / "check", batch.head)
        if not check.gave_answer:
            return failed_check(check)
        if check.cause is Cause.EXIT:
            return answered(Cause.EXIT, check.output, exit_code=check.exit_code)
    retried(lambda: context.repository.publish(batch.head, context.job.own_branch), context.stop.wait)
    members = [{"id": item.id, "commit": item.commit} for item in context.job.members]
    return answered(Cause.OK, {"members": members}, commit=batch.head)


def isolate(context: JobContext) -> Outcome:
    """Find the first member whose work makes the steps fail. The base is tried too, so nobody pays for it."""
    batch = _stack(context)
    culprits = _refused(batch)
    if culprits:
        return _isolated("found", [item.id for item in culprits], "does not fit with the others")
    heads = [batch.base, *(branch.stacked_commit for branch in batch.branches)]
    last = len(heads) - 1
    check = _probe(context, last, heads[last])
    if not check.gave_answer:
        return failed_check(check)
    if check.cause is Cause.OK:
        return _isolated("inconclusive", [], "the whole group passes here, so the failure does not repeat")
    span, broken = whole_stack(last), check
    while not span.is_narrowed:
        (cut,) = choose_cuts(span, 1)
        check = _probe(context, cut, heads[cut])
        if not check.gave_answer:
            return failed_check(check)
        if check.cause is Cause.EXIT:
            broken = check
        span = narrow(span, {cut: check.cause is Cause.EXIT})
    if span.failing == 0:
        reason = f"the base fails without any member\n{broken.output.get('reason', '')}"
        return _isolated("base_broken", [], reason)
    # The builder of this member reads only this, so it has to say what was red.
    reason = f"the steps fail from this member on\n{broken.output.get('reason', '')}"
    return _isolated("found", [batch.branches[span.failing - 1].id], reason)


def merge(context: JobContext) -> Outcome:
    """Advance the target branch to the approved commit, only if it still is where the approval saw it."""
    place = context.job.place
    context.repository.require([place.start_commit, place.expected_base])
    context.require_lease()
    if context.repository.advance(place.branch, place.start_commit, place.expected_base):
        return answered(Cause.OK, {"result": "merged"}, commit=place.start_commit)
    reason = f"{place.branch} is no longer at {place.expected_base}; nothing was pushed"
    return answered(Cause.EXIT, {"result": "base_moved", "reason": reason})


def _stack(context: JobContext) -> Batch:
    """Build the stack in a tree of its own; a repetition after a crash gives the same members and order."""
    job, tree = context.job, context.path / "stack"
    base = job.place.start_commit
    context.repository.require([base, *(member.commit for member in job.members)])
    context.check_out(base, tree)
    git(tree, "update-ref", "refs/merge-train/target", base)
    # Merges carry the name of the owner of this machine; a machine without one still has to be able to commit.
    for key, value in (("user.name", "astronous"), ("user.email", "worker@localhost")):
        if attempt(tree, "config", key).returncode:
            git(tree, "config", key, value)
    state = context.path / "stack-state"
    settings = parse_settings({**job.rules, "repository": str(tree)}, state)
    branches = tuple(Branch(member.id, member.commit, member.depends_on) for member in job.members)
    empty = Batch(1, Track.STANDARD, 1, BatchState.ASSEMBLING, base)
    stacker = Stacker(
        StackRepository(tree, "origin", "target"), Store(state, context.tools.wall_clock), settings
    )
    batch = stacker.stack(replace(empty, queued=branches))
    git(tree, "checkout", "--quiet", "--detach", batch.head)
    context.repository.collect(tree, context.path.name)
    return batch


def _probe(context: JobContext, position: int, commit: str) -> Check:
    return run_check(context, Path(context.path / f"probe-{position}"), commit)


def _refused(batch: Batch) -> list[Ejection]:
    return [item for item in batch.ejections if item.kind not in _HARMLESS]


def _isolated(result: str, culprits: list[str], reason: str) -> Outcome:
    return answered(Cause.OK, {"result": result, "culprits": culprits, "reason": reason})


def _describe(item: Ejection) -> dict[str, Any]:
    return {"id": item.id, "kind": item.kind.value, "reason": item.reason, "files": list(item.files)}
