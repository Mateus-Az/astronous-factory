"""The operations of cleanup in the order that keeps them safe: list is free; apply takes the single-run lock and
refuses on old facts."""

import fcntl
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from astronous.common.errors import ConfigError
from astronous.common.files import write_json
from astronous.safety.cleanup.audit import Scope, build_audit
from astronous.safety.cleanup.context import Context
from astronous.safety.cleanup.errors import BusyError, FactsStaleError
from astronous.safety.cleanup.execute import execute
from astronous.safety.cleanup.model import Audit, Execution, Kind
from astronous.safety.cleanup.owners import Register, RemoteWork


@dataclass(frozen=True)
class Launch:
    """Remote work the caller has just started."""

    work_id: str
    machine: str
    owner: str
    local_pid: int
    remote_pid: int
    command_prefix: str
    folder: str
    deadline_seconds: int


def list_candidates(ctx: Context, scope: Scope) -> Audit:
    """Audit without touching anything but the report in the data directory."""
    audit = build_audit(ctx, scope)
    write_json(ctx.config.data_dir / "audit.json", audit.to_dict())
    return audit


def clean_up(ctx: Context, scope: Scope, *, wide: bool) -> tuple[Audit, Execution]:
    """Audit, then remove what is safe. Only one run at a time, and only on fresh facts.

    Raises:
        BusyError: Another cleanup is running.
        FactsStaleError: The facts file is missing, unreadable or older than `facts.max_age_minutes`.
    """
    with _single_run(ctx.config.data_dir / "lock"):
        limit = ctx.config.facts.max_age_minutes
        if ctx.facts.is_stale(limit):
            age = "unreadable" if ctx.facts.age_minutes is None else f"{ctx.facts.age_minutes:.0f} min old"
            raise FactsStaleError(
                f"the facts are {age} (limit {limit:g} min): nothing was removed. {ctx.facts.problem} "
                "Check that whatever writes them is running, or list without --apply."
            )
        audit = list_candidates(ctx, scope)
        execution = execute(ctx, audit, wide=wide, may_prune=_covers_every_worktree(ctx, scope))
        write_json(ctx.config.data_dir / "execution.json", execution.to_dict())
    return audit, execution


def _covers_every_worktree(ctx: Context, scope: Scope) -> bool:
    """A missing root may be a disk that is not mounted, so the records of its worktrees are kept."""
    root = ctx.config.worktrees.root
    return Kind.WORKTREE in scope.kinds and scope.owner is None and (root is None or root.is_dir())


def register_work(ctx: Context, launch: Launch) -> RemoteWork:
    """Record remote work with the identity of both processes.

    Raises:
        ConfigError: The remote or the local process is not running, so there is nothing to identify it by.
    """
    remote = ctx.table.find(launch.machine, launch.remote_pid)
    local_started = ctx.services.local_start(launch.local_pid)
    if remote is None:
        raise ConfigError(
            f"process {launch.remote_pid} is not running on {launch.machine}; start the work first"
        )
    if local_started is None:
        raise ConfigError(f"local process {launch.local_pid} is not running; pass the pid of the launcher")
    work = RemoteWork(
        work_id=launch.work_id,
        machine=launch.machine,
        owner=launch.owner,
        local_pid=launch.local_pid,
        local_started_at=local_started,
        remote_pid=launch.remote_pid,
        remote_started_at=remote.started_at,
        command_prefix=launch.command_prefix,
        folder=launch.folder,
        registered_at=ctx.now,
        deadline_seconds=launch.deadline_seconds,
    )
    Register(ctx.config.data_dir).add(work)
    return work


@contextmanager
def _single_run(lock: Path) -> Iterator[None]:
    """Hold the lock without waiting. The kernel drops it if the process dies, so it never stays stuck."""
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("a") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise BusyError(
                "another cleanup is running (it holds the lock); try again when it ends"
            ) from error
        yield
