"""Reads a project folder without running anything from it.

Only names, sizes and the start of a few small text files are read. Links are never followed and nothing outside the folder is opened.
"""

import os
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from astronous.interface.onboarding.errors import OnboardingError
from astronous.interface.onboarding.glob import matches
from astronous.interface.onboarding.model import ProjectFacts

REMOTE_URL = re.compile(r'\[remote "origin"\][^\[]*?\burl\s*=\s*(\S+)', re.DOTALL)
CREDENTIALS = re.compile(r"^(?P<scheme>[a-z][a-z0-9+.-]*://)[^/@]+@")


@dataclass(frozen=True)
class ScanLimits:
    max_files: int = 20_000
    max_depth: int = 8
    max_text_bytes: int = 64 * 1024
    max_texts: int = 400


def scan(
    root: Path, ignore_dirs: frozenset[str], readable: Iterable[str], limits: ScanLimits | None = None
) -> ProjectFacts:
    """Walk the folder in a fixed order and collect its facts.

    Raises:
        OnboardingError: The path is not a readable folder.
    """
    limits = limits or ScanLimits()
    if not root.is_dir():
        raise OnboardingError(f"{root} is not a folder; give the folder of the project")
    patterns = tuple(readable)
    files: list[str] = []
    texts: dict[str, str] = {}
    counts: dict[str, int] = {}
    total = 0
    truncated = False
    for relative, size in _walk(root, ignore_dirs, limits):
        if len(files) >= limits.max_files:
            truncated = True
            break
        files.append(relative)
        total += size
        suffix = Path(relative).suffix.lower()
        counts[suffix] = counts.get(suffix, 0) + 1
        if len(texts) < limits.max_texts and _wanted(relative, patterns):
            texts[relative] = _read_start(root / relative, limits.max_text_bytes)
    repository, branch = _git_facts(root)
    return ProjectFacts(
        root_name=root.resolve().name,
        files=frozenset(files),
        texts=texts,
        extension_counts=counts,
        total_bytes=total,
        truncated=truncated,
        repository=repository,
        branch=branch,
    )


def _wanted(relative: str, patterns: tuple[str, ...]) -> bool:
    return any(matches(pattern, relative) or matches("**/" + pattern, relative) for pattern in patterns)


def _walk(root: Path, ignore_dirs: frozenset[str], limits: ScanLimits) -> Iterable[tuple[str, int]]:
    pending: list[tuple[Path, str, int]] = [(root, "", 0)]
    while pending:
        folder, prefix, depth = pending.pop()
        try:
            with os.scandir(folder) as entries:
                ordered = sorted(entries, key=lambda entry: entry.name)
        except OSError:
            continue
        subfolders = []
        for entry in ordered:
            relative = prefix + entry.name
            if entry.is_dir(follow_symlinks=False):
                if entry.name not in ignore_dirs and depth < limits.max_depth:
                    subfolders.append((Path(entry.path), relative + "/", depth + 1))
            elif entry.is_file(follow_symlinks=False):
                yield relative, _size(entry)
        pending.extend(reversed(subfolders))


def _size(entry: os.DirEntry[str]) -> int:
    try:
        return entry.stat(follow_symlinks=False).st_size
    except OSError:
        return 0


def _read_start(path: Path, limit: int) -> str:
    try:
        with path.open("rb") as stream:
            return stream.read(limit).decode("utf-8", errors="replace")
    except OSError:
        return ""


def _git_facts(root: Path) -> tuple[str | None, str | None]:
    git = root / ".git"
    if not git.is_dir():
        return None, None
    return _remote(_read_start(git / "config", 32 * 1024)), _branch(_read_start(git / "HEAD", 1024))


def _remote(config: str) -> str | None:
    found = REMOTE_URL.search(config)
    if found is None:
        return None
    return CREDENTIALS.sub(r"\g<scheme>", found.group(1))


def _branch(head: str) -> str | None:
    prefix = "ref: refs/heads/"
    return head.strip().removeprefix(prefix) if head.startswith(prefix) else None
