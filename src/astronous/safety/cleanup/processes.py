"""Orphan processes: work left on a machine by an owner that is gone, and processes inside the worktree of a
finished request. A process is signaled only after its identity (start time and command) and the end of its owner
are proved; it never matches by name."""

import re
from collections.abc import Callable, Sequence
from functools import partial
from pathlib import PurePath, PurePosixPath, PureWindowsPath

from astronous.common.errors import AdapterError
from astronous.common.paths import comparable
from astronous.safety.cleanup.context import Context
from astronous.safety.cleanup.model import Candidate, Entry, Findings, Kind, ProcessTarget
from astronous.safety.cleanup.owners import RemoteWork
from astronous.safety.cleanup.probe import LOCAL, START_TOLERANCE_SECONDS, Process, same_process
from astronous.safety.cleanup.reservations import Reservation

MIN_FOLDER_DEPTH = 4
"""A folder removed with its process must be at least this deep (`/` counts), so it cannot be a system directory."""


def process_entries(
    ctx: Context, works: Sequence[RemoteWork], reservations: Sequence[Reservation], owner: str | None
) -> list[Entry]:
    """Assess every process that one of the three sources points to, once each."""
    seen: set[tuple[str, int]] = set()
    entries: list[Entry] = []
    for work in works:
        _collect(entries, seen, (work.machine, work.remote_pid), partial(assess_registered, ctx, work), owner)
    for reservation in reservations:
        key = (reservation.machine, reservation.pid)
        if reservation.expires_at <= ctx.now:
            _collect(entries, seen, key, partial(assess_reserved, ctx, reservation), owner)
        else:
            seen.add(key)
    machines = sorted({LOCAL, *(w.machine for w in works), *(r.machine for r in reservations)})
    for machine in machines:
        _collect_strays(ctx, machine, entries, seen, owner)
    return entries


def _collect(
    entries: list[Entry],
    seen: set[tuple[str, int]],
    key: tuple[str, int],
    assess: Callable[[], Candidate | None],
    owner: str | None,
) -> None:
    if key in seen:
        return
    candidate = assess()
    if candidate:
        seen.add(key)
        if owner in (None, candidate.owner):
            entries.append(Entry(candidate, assess))


def assess_registered(ctx: Context, work: RemoteWork) -> Candidate | None:
    process = ctx.table.find(work.machine, work.remote_pid)
    if process is None:
        return None
    found = Findings()
    found.require(
        same_process(process, work.remote_started_at, work.command_prefix),
        "pid, start time and command match the registration",
        "the pid was reused: its start time or command changed",
    )
    _launcher_finished(ctx, work, found)
    _owner_idle(ctx, work.owner, found, unknown_is_doubt=False)
    return _candidate(ctx, work.machine, process, work.owner, found, work.folder)


def assess_reserved(ctx: Context, reservation: Reservation) -> Candidate | None:
    process = ctx.table.find(reservation.machine, reservation.pid)
    if process is None:
        return None
    found = Findings(proofs=["the reservation expired"])
    found.require(
        same_process(process, reservation.process_started_at),
        "pid and start time match the reservation",
        "the pid was reused: its start time differs from the reservation",
    )
    found.require(
        not ctx.protected_command(process.command),
        "not an agent or connection",
        "it is an agent or a connection",
    )
    _owner_idle(ctx, reservation.owner, found, unknown_is_doubt=True)
    return _candidate(ctx, reservation.machine, process, reservation.owner, found, "")


def assess_stray(ctx: Context, machine: str, pid: int, owner: str) -> Candidate | None:
    process = ctx.table.find(machine, pid)
    if process is None or owner not in _worktree_owners(ctx, process) or _unfinished_owner(ctx, process):
        return None
    found = Findings(
        proofs=[
            f"request {owner} is finished",
            "its worktree is the process directory or is named in its command",
        ]
    )
    found.require(
        not ctx.protected_command(process.command),
        "not an agent or connection",
        "it is an agent or a connection",
    )
    old_enough = ctx.now - process.started_at >= ctx.config.processes.min_age_seconds
    found.require(old_enough, "older than the minimum age", "younger than the minimum age")
    found.require(process.user == ctx.services.user, "owned by this user", f"owned by user {process.user}")
    return _candidate(ctx, machine, process, owner, found, "")


def terminate(ctx: Context, target: ProcessTarget) -> str:
    """Signal the whole group (or only the pid, when `alone`), wait, then force what is left.

    A parent killed alone leaves children holding memory, so the group gets the polite signal first.

    Raises:
        AdapterError: A signal could not be sent and the process is still there.
    """
    ctx.table.require(target.machine)
    receiver = str(target.pid) if target.alone else f"-{target.pgid}"
    _send(ctx, target, "TERM", receiver)
    ctx.services.sleep(ctx.config.processes.term_wait_seconds)
    ctx.refresh()
    result = "terminated"
    if _running(ctx, target):
        _send(ctx, target, "KILL", receiver)
        result = "terminated, then killed"
        ctx.refresh()
        if _running(ctx, target):
            raise AdapterError(f"{target.machine}: process {target.pid} is still running after SIGKILL")
    if _removable_folder(target.folder):
        result += _remove_folder(ctx, target)
    ctx.refresh()
    return result


def _remove_folder(ctx: Context, target: ProcessTarget) -> str:
    """Remove the folder of a process that ended, unless another process still works in it."""
    folder = comparable(target.folder)
    inside = (
        p for p in ctx.table.require(target.machine) if f"{comparable(p.cwd)}/".startswith(f"{folder}/")
    )
    other = next(inside, None)
    if other:
        return f"; folder {target.folder} kept: process {other.pid} works in it"
    ctx.services.run(target.machine, ["rm", "-rf", "--", target.folder])
    return f"; folder {target.folder} removed"


def _send(ctx: Context, target: ProcessTarget, signal: str, receiver: str) -> None:
    try:
        ctx.services.run(target.machine, ["kill", f"-{signal}", "--", receiver])
    except AdapterError:
        ctx.refresh()
        if _running(ctx, target):
            raise


def _running(ctx: Context, target: ProcessTarget) -> bool:
    """Tell whether the process is there.

    Raises:
        AdapterError: The machine does not answer, so nothing that needs the process gone may follow.
    """
    ctx.table.require(target.machine)
    process = ctx.table.find(target.machine, target.pid)
    return process is not None and abs(process.started_at - target.started_at) <= START_TOLERANCE_SECONDS


def _removable_folder(folder: str) -> bool:
    if not folder:
        return False
    path: PurePath = PurePosixPath(folder) if folder.startswith("/") else PureWindowsPath(folder)
    return path.is_absolute() and ".." not in path.parts and len(path.parts) >= MIN_FOLDER_DEPTH


def _launcher_finished(ctx: Context, work: RemoteWork, found: Findings) -> None:
    started = ctx.services.local_start(work.local_pid)
    alive = started is not None and abs(started - work.local_started_at) <= START_TOLERANCE_SECONDS
    if not alive:
        found.proofs.append("the local process that launched it is gone")
        return
    limit = work.registered_at + work.deadline_seconds + ctx.config.processes.owner_grace_seconds
    found.require(
        ctx.now > limit,
        "its deadline and the grace period have passed",
        "its launcher is alive and within the deadline",
    )


def _owner_idle(ctx: Context, owner: str, found: Findings, *, unknown_is_doubt: bool) -> None:
    facts = ctx.facts
    if not facts.readable:
        found.doubts.append(f"the facts are unreadable: {facts.problem}")
    elif reason := facts.in_use(owner, ctx.config.facts.finished_stages):
        found.blockers.append(reason)
    elif unknown_is_doubt and facts.stage(owner) is None:
        found.doubts.append(f"{owner} is not a request the facts know")
    else:
        found.proofs.append(f"no request or open batch in use names {owner}")


def _candidate(
    ctx: Context, machine: str, process: Process, owner: str, found: Findings, folder: str
) -> Candidate:
    group = ctx.table.group(machine, process.pgid)
    alone = (
        process.pgid != process.pid
        or (machine == LOCAL and process.pgid == ctx.services.own_group)
        or any(ctx.protected_command(member.command) or _unfinished_owner(ctx, member) for member in group)
    )
    target = ProcessTarget(
        machine, process.pid, process.pgid, process.started_at, process.command[:100], folder, alone
    )
    return Candidate(
        f"process:{machine}:{process.pid}",
        Kind.PROCESS,
        f"{machine}:{process.pid}",
        owner,
        found,
        process=target,
    )


def _collect_strays(
    ctx: Context, machine: str, entries: list[Entry], seen: set[tuple[str, int]], owner: str | None
) -> None:
    for process in ctx.table.processes(machine):
        owners = _worktree_owners(ctx, process)
        if owners and process.pid != ctx.services.own_pid and not _unfinished_owner(ctx, process):
            assess = partial(assess_stray, ctx, machine, process.pid, owners[0])
            _collect(entries, seen, (machine, process.pid), assess, owner)


def _unfinished_owner(ctx: Context, process: Process) -> str | None:
    """Return a request that is not proved finished, or sits in an open batch, and whose worktree the process uses."""
    finished = ctx.config.facts.finished_stages
    return next(
        (
            item
            for item in _worktree_owners(ctx, process)
            if ctx.facts.stage(item) not in finished or ctx.facts.in_use(item, finished)
        ),
        None,
    )


def _worktree_owners(ctx: Context, process: Process) -> list[str]:
    """Return the requests whose worktrees are the directory of the process or are named in its command."""
    root = ctx.config.worktrees.root
    if root is None:
        return []
    root_text = str(root).replace("\\", "/").rstrip("/")
    haystack = f"{process.cwd} {process.command}".replace("\\", "/")
    ignores_case = comparable(str(root)) != root_text
    if not ignores_case and root_text not in haystack:
        return []
    # A longer path that only ends like the root, such as a copy of it on another disk, is not the root.
    reference = re.compile(
        rf"(?<![\w./:-]){re.escape(root_text)}/([^/\s\"']+)", re.IGNORECASE if ignores_case else 0
    )
    names = reference.findall(haystack)
    matches = (ctx.config.worktrees.owner_pattern.match(name) for name in names)
    return [match.group("owner") for match in matches if match]
