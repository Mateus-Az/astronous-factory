"""Worktrees of finished requests. One is removed only when Git itself proves nothing in it is lost: clean, published
and already in main. The request state alone never decides."""

import os
from contextlib import suppress
from fnmatch import fnmatch
from functools import partial
from pathlib import Path

from astronous.common.paths import comparable
from astronous.safety.cleanup import git
from astronous.safety.cleanup.context import Context
from astronous.safety.cleanup.model import Candidate, Entry, Findings, Kind, Verdict, printable
from astronous.safety.cleanup.probe import LOCAL


def worktree_entries(ctx: Context, owner: str | None) -> list[Entry]:
    root = ctx.config.worktrees.root
    if root is None or not root.is_dir():
        return []
    entries = []
    for directory in sorted(root.iterdir()):
        if directory.is_dir() and owner in (None, owner_of(ctx, directory.name)):
            assess = partial(assess_worktree, ctx, directory)
            candidate = assess()
            if candidate:
                entries.append(Entry(candidate, assess))
    return entries


def owner_of(ctx: Context, name: str) -> str:
    match = ctx.config.worktrees.owner_pattern.match(name)
    return match.group("owner") if match else name


def assess_worktree(ctx: Context, path: Path) -> Candidate | None:
    if not path.is_dir():
        return None
    real, owner = path.resolve(), owner_of(ctx, path.name)
    found = Findings()
    _check_place(ctx, path, real, found)
    _check_request(ctx, owner, found)
    if not found.blockers:
        _check_git(ctx, path, real, found)
    size = _tree_size(real) if found.verdict is Verdict.SAFE else 0
    return Candidate(
        f"worktree:{printable(path.name)}", Kind.WORKTREE, str(real), owner, found, size_bytes=size
    )


def remove(path: Path) -> str:
    git.remove_worktree(path)
    return "removed"


def _check_place(ctx: Context, path: Path, real: Path, found: Findings) -> None:
    settings, repository = ctx.config.worktrees, ctx.config.git.repository
    reserved = (repository is not None and real == repository.resolve()) or any(
        fnmatch(name, pattern) for name in (path.name, real.name) for pattern in settings.protected
    )
    found.require(not reserved, "not a reserved worktree", "reserved worktree")
    root = settings.root.resolve() if settings.root else None
    found.require(
        not path.is_symlink() and root in real.parents,
        "inside the worktrees root",
        "outside the worktrees root (a link?)",
    )
    found.require((path / ".git").exists(), "is a Git working copy", "has no .git")


def _check_request(ctx: Context, owner: str, found: Findings) -> None:
    facts = ctx.facts
    if not facts.readable:
        found.doubts.append(f"the facts are unreadable: {facts.problem}")
        return
    stage = facts.stage(owner)
    if reason := facts.in_use(owner, ctx.config.facts.finished_stages):
        found.blockers.append(reason)
    elif stage in ctx.config.facts.finished_stages:
        found.proofs.append(f"request {owner} is finished ({stage})")
    elif ctx.config.worktrees.remove_unowned:
        found.proofs.append("no request owns it, and unowned worktrees may go")
    else:
        found.doubts.append("no known request owns it; set worktrees.remove_unowned to remove such worktrees")


def _is_inside(cwd: str, folder: Path) -> bool:
    target, current = comparable(str(folder)), comparable(cwd)
    return current == target or current.startswith(f"{target}/")


def _check_git(ctx: Context, path: Path, real: Path, found: Findings) -> None:
    inside = [p for p in ctx.table.processes(LOCAL) if _is_inside(p.cwd, real)]
    if LOCAL in ctx.table.unreachable:
        found.doubts.append("the processes of this machine could not be listed")
    found.require(
        not inside, "no process inside", f"a process is running inside (pid {inside[0].pid if inside else 0})"
    )
    operation = git.open_operation(path)
    found.require(
        operation is None, "no Git operation in progress", f"Git operation in progress: {operation}"
    )
    found.require(not git.is_dirty(path), "no edited or untracked file", "edited or untracked files")
    remote = ctx.config.git.remote
    unpublished = git.unpublished_commits(path, remote)
    found.require(
        unpublished == 0, f"every commit is on {remote}", f"commits missing on {remote}: {unpublished}"
    )
    proof = git.proof_in_main(path, "HEAD", ctx.config.git.main_refs)
    found.require(proof is not None, proof or "", "Git does not find HEAD in main")


def _tree_size(path: Path) -> int:
    total = 0
    for directory, _, names in os.walk(path):
        for name in names:
            # A file may go while the tree is measured.
            with suppress(FileNotFoundError):
                total += (Path(directory) / name).lstat().st_size
    return total
