"""Builds the audit: every candidate, with its proofs and blockers. It only reads."""

from dataclasses import dataclass

from astronous.safety.cleanup import git
from astronous.safety.cleanup.captures import capture_entries
from astronous.safety.cleanup.context import BYTES_PER_GB, Context, disk_path
from astronous.safety.cleanup.model import Audit, Entry, Kind
from astronous.safety.cleanup.owners import Register
from astronous.safety.cleanup.processes import process_entries
from astronous.safety.cleanup.reservations import load_reservations
from astronous.safety.cleanup.worktrees import worktree_entries

_KIND_ORDER = {Kind.PROCESS: 0, Kind.WORKTREE: 1, Kind.CAPTURE: 2}


@dataclass(frozen=True)
class Scope:
    """What to look at: some kinds, and optionally the candidates of one request."""

    kinds: frozenset[Kind] = frozenset(Kind)
    owner: str | None = None


def build_audit(ctx: Context, scope: Scope) -> Audit:
    entries: list[Entry] = []
    if Kind.PROCESS in scope.kinds:
        works = Register(ctx.config.data_dir).all()
        reservations = load_reservations(ctx.config.processes.reservations_file)
        entries += process_entries(ctx, works, reservations, scope.owner)
    if Kind.WORKTREE in scope.kinds:
        entries += worktree_entries(ctx, scope.owner)
    if Kind.CAPTURE in scope.kinds:
        entries += capture_entries(ctx, scope.owner)
    entries.sort(key=lambda e: (_KIND_ORDER[e.candidate.kind], e.candidate.id))
    repository = ctx.config.git.repository
    return Audit(
        generated_at=ctx.now,
        free_gb=round(ctx.services.free_bytes(disk_path(ctx)) / BYTES_PER_GB, 1),
        facts_age_minutes=ctx.facts.age_minutes,
        facts_stale=ctx.facts.is_stale(ctx.config.facts.max_age_minutes),
        prunable_worktrees=git.prunable_count(repository) if repository else 0,
        entries=tuple(entries),
        problems=tuple(f"{machine}: {reason}" for machine, reason in sorted(ctx.table.unreachable.items())),
    )
