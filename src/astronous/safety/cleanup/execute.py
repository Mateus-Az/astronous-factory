"""Acts on an audit: looks at each safe candidate again, then removes it, within a volume brake.

The audit may be seconds old; an agent can have reopened a worktree since. Nothing is removed on the strength
of the audit alone.
"""

import json
from collections.abc import Callable
from pathlib import Path

from astronous.common.errors import AstronousError
from astronous.common.files import append_line
from astronous.safety.cleanup import git
from astronous.safety.cleanup.captures import delete
from astronous.safety.cleanup.context import BYTES_PER_GB, Context, disk_path
from astronous.safety.cleanup.model import Audit, Candidate, Entry, Execution, Kind, Verdict, printable
from astronous.safety.cleanup.processes import terminate
from astronous.safety.cleanup.worktrees import remove


def execute(ctx: Context, audit: Audit, *, wide: bool, may_prune: bool = False) -> Execution:
    """Remove what is safe now. `wide` lifts the volume brake; nothing else.

    `may_prune` also forgets the records of worktrees whose folder is gone, whoever owned them.
    One failure is recorded and the rest go on. Processes go first, then the heaviest items.
    """
    result = Execution(executed_at=ctx.now)
    order = sorted(
        audit.entries,
        key=lambda e: (e.candidate.kind is not Kind.PROCESS, -e.candidate.size_bytes, e.candidate.id),
    )
    for entry in order:
        _handle(ctx, entry, result, wide=wide)
    repository = ctx.config.git.repository
    if repository and may_prune:
        _guarded(result, "worktree-prune", lambda: git.prune(repository))
    result.free_gb_after = round(ctx.services.free_bytes(disk_path(ctx)) / BYTES_PER_GB, 1)
    return result


def _handle(ctx: Context, entry: Entry, result: Execution, *, wide: bool) -> None:
    candidate = entry.candidate
    if candidate.verdict is not Verdict.SAFE:
        reasons = [*candidate.findings.blockers, *candidate.findings.doubts]
        result.kept.append({"id": candidate.id, "reason": "; ".join(reasons)})
    elif not wide and _brake_reached(ctx, result, candidate.size_bytes):
        result.kept.append({"id": candidate.id, "reason": "volume brake: raise limits or use --wide"})
    else:
        _remove_if_still_safe(ctx, entry, result)


def _brake_reached(ctx: Context, result: Execution, next_bytes: int) -> bool:
    limits = ctx.config.limits
    return (
        len(result.removed) >= limits.max_items_per_run
        or result.freed_bytes + next_bytes > limits.max_gb_per_run * BYTES_PER_GB
    )


def _remove_if_still_safe(ctx: Context, entry: Entry, result: Execution) -> None:
    ctx.refresh()
    fresh = entry.reassess()
    if fresh is None or fresh.verdict is not Verdict.SAFE:
        why = "it is gone" if fresh is None else "; ".join([*fresh.findings.blockers, *fresh.findings.doubts])
        result.kept.append({"id": entry.candidate.id, "reason": f"changed since the audit: {why}"})
        return
    _guarded(result, fresh.id, lambda: _act(ctx, fresh, result))


def _act(ctx: Context, candidate: Candidate, result: Execution) -> None:
    summary, freed = _perform(ctx, candidate)
    result.removed.append({"id": candidate.id, "result": summary, "bytes": freed})
    result.freed_bytes += freed
    record = {
        "at": int(ctx.now),
        "id": candidate.id,
        "target": candidate.target,
        "result": summary,
        "bytes": freed,
        "proofs": candidate.findings.proofs,
    }
    append_line(ctx.config.data_dir / "history.jsonl", json.dumps(record, sort_keys=True))


def _perform(ctx: Context, candidate: Candidate) -> tuple[str, int]:
    if candidate.process:
        return terminate(ctx, candidate.process), 0
    if candidate.kind is Kind.WORKTREE:
        return remove(Path(candidate.target)), candidate.size_bytes
    return delete(ctx, candidate)


def _guarded(result: Execution, name: str, action: Callable[[], None]) -> None:
    try:
        action()
    except (OSError, AstronousError) as error:
        result.failed.append({"id": name, "error": printable(str(error))})
