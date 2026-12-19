"""Old captures: images, recordings and other heavy output of finished work. Only configured extensions are touched,
never through a link, never outside the root, never what a verdict or a citation still needs."""

import os
from functools import partial
from pathlib import Path

from astronous.common.trees import remove_file
from astronous.safety.cleanup import git
from astronous.safety.cleanup.context import BYTES_PER_GB, Context
from astronous.safety.cleanup.model import Candidate, CaptureFile, Entry, Findings, Kind, Verdict, printable

SECONDS_PER_DAY = 86400


def capture_entries(ctx: Context, owner: str | None) -> list[Entry]:
    entries = []
    citations = _citations(ctx)
    for root in ctx.config.captures.roots:
        folders = sorted(root.iterdir()) if root.is_dir() else []
        for folder in (f for f in folders if _is_own_folder(f) and owner in (None, f.name)):
            candidate = assess_capture(ctx, folder, root, citations)
            if candidate:
                entries.append(Entry(candidate, partial(assess_capture, ctx, folder, root, None)))
    return entries


def assess_capture(ctx: Context, folder: Path, root: Path, citations: str | None) -> Candidate | None:
    """Judge one folder. `citations=None` reads them again, as the last look before acting must."""
    if not _is_own_folder(folder):
        return None
    found = Findings()
    _check_facts(ctx, folder.name, found)
    files: tuple[CaptureFile, ...] = ()
    if found.verdict is Verdict.SAFE:
        files = _expired_files(ctx, folder, root, _citations(ctx) if citations is None else citations)
    if found.verdict is Verdict.SAFE and not files:
        return None
    if found.verdict is Verdict.SAFE and folder.name not in ctx.facts.batches:
        _check_branch(ctx, folder.name, found)
    if found.verdict is Verdict.SAFE:
        found.proofs.append(
            "only expired files, or files while the disk is below its goal, outside every keep rule"
        )
    else:
        files = ()
    return Candidate(
        f"capture:{printable(str(folder))}",
        Kind.CAPTURE,
        str(folder),
        folder.name,
        found,
        size_bytes=sum(item.size for item in files),
        files=files,
    )


def _is_own_folder(folder: Path) -> bool:
    """A link named after one request may lead to the captures of another."""
    return folder.is_dir() and not folder.is_symlink()


def delete(ctx: Context, candidate: Candidate) -> tuple[str, int]:
    """Delete the files of a candidate and return (summary, bytes freed).

    A file inside the retention goes only while the disk is still below its goal; a link is never followed.
    """
    goal = ctx.config.captures.free_disk_goal_gb * BYTES_PER_GB
    deleted = freed = left = 0
    for item in candidate.files:
        path = Path(item.path)
        if not item.expired and ctx.services.free_bytes(path.parent) >= goal:
            continue
        if path.exists() and not path.is_symlink():
            size = path.stat().st_size
            try:
                remove_file(path)
            except PermissionError:
                left += 1  # Somebody looks at it; the others still go, and the next run tries it again.
                continue
            freed += size
            deleted += 1
    return f"{deleted} files" + (f", {left} in use" if left else ""), freed


def _check_facts(ctx: Context, name: str, found: Findings) -> None:
    facts = ctx.facts
    if not facts.readable:
        found.doubts.append(f"the facts are unreadable: {facts.problem}")
    elif reason := facts.in_use(name, ctx.config.facts.finished_stages):
        found.blockers.append(reason)
    elif name in facts.batches:
        _check_batch(ctx, name, found)
    else:
        _check_request(ctx, name, found)


def _check_batch(ctx: Context, name: str, found: Findings) -> None:
    keep = ctx.config.captures.keep_merged_batches
    if not ctx.facts.batches[name].merged:
        found.blockers.append(f"batch {name} is not merged (it may wait for approval)")
    elif name in ctx.facts.newest_merged(keep):
        found.blockers.append(f"one of the newest {keep} merged batches: the visual reference")
    else:
        found.proofs.append(f"batch {name} is merged and not among the newest {keep}")


def _check_request(ctx: Context, name: str, found: Findings) -> None:
    if ctx.facts.stage(name) is None:
        found.blockers.append(f"{name} is neither a known batch nor a known request")
    elif ctx.config.git.repository is None:
        found.doubts.append("git.repository is not set, so the branch cannot be proved in main")
    else:
        found.proofs.append(f"request {name} is finished")


def _check_branch(ctx: Context, name: str, found: Findings) -> None:
    """Ask Git last, and only when there is something to delete: it costs several processes for each request."""
    if ctx.config.git.repository is None:
        return
    branch = ctx.config.git.branch_template.format(owner=name)
    proof = git.proof_in_main(ctx.config.git.repository, branch, ctx.config.git.main_refs)
    found.require(proof is not None, proof or "", f"branch {branch} is not proved to be in main")


def _expired_files(ctx: Context, folder: Path, root: Path, citations: str) -> tuple[CaptureFile, ...]:
    settings = ctx.config.captures
    cutoff = ctx.now - settings.retention_days * SECONDS_PER_DAY
    low_disk = ctx.services.free_bytes(root) < settings.free_disk_goal_gb * BYTES_PER_GB
    ranked = []
    for directory, _, names in os.walk(folder):
        for name in names:
            path = Path(directory) / name
            extension = path.suffix.lower()
            if extension not in settings.extensions:
                continue
            try:
                status = path.lstat()
            except FileNotFoundError:
                continue
            modified = status.st_mtime
            if (modified < cutoff or low_disk) and not _kept(ctx, path, folder, root, citations):
                item = CaptureFile(str(path), status.st_size, modified < cutoff)
                ranked.append((settings.extensions.index(extension), modified, item))
    return tuple(item for *_, item in sorted(ranked, key=lambda r: (r[0], r[1], r[2].path)))


def _kept(ctx: Context, path: Path, folder: Path, root: Path, citations: str) -> bool:
    if path.is_symlink() or root.resolve() not in path.resolve().parents:
        return True
    relative = path.relative_to(root)
    names = (str(path), str(relative), relative.as_posix())
    if any(name in citations for name in (*names, _spelled(relative.as_posix()))):
        return True
    directory = path.parent
    while True:
        if any((directory / marker).exists() for marker in ctx.config.captures.keep_markers):
            return True
        if directory == folder:
            return False
        directory = directory.parent


def _spelled(text: str) -> str:
    """Spell names alike: Windows writes `shots\\home.png`, twice the backslash in JSON, and ignores case."""
    return text.replace("\\\\", "/").replace("\\", "/").casefold()


def _citations(ctx: Context) -> str:
    """The text of every citation file of a request that is not finished: what it names must stay."""
    settings, finished = ctx.config.captures, ctx.config.facts.finished_stages
    texts = []
    for root in settings.roots:
        for folder in sorted(root.iterdir()) if root.is_dir() else []:
            if ctx.facts.readable and ctx.facts.stage(folder.name) in finished:
                continue
            texts += [
                (folder / name).read_text(encoding="utf-8", errors="ignore")
                for name in settings.citation_files
                if (folder / name).is_file()
            ]
    text = "\n".join(texts)
    return f"{text}\n{_spelled(text)}"
