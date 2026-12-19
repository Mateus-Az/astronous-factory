"""Collects the files a job must leave as proof, and says which variant left none."""

import glob
import hashlib
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from astronous.common.errors import AdapterError
from astronous.worker.model import Evidence

MAX_BYTES = 64 << 20
_VARIANT = "{variant}"


@dataclass(frozen=True)
class Found:
    evidence: tuple[Evidence, ...] = ()
    files: dict[str, Path] = field(default_factory=dict)
    missing: tuple[str, ...] = ()
    """Variants without any file. The job has no valid answer while there is one."""


@dataclass(frozen=True)
class Request:
    tree: Path
    pattern: str
    variants: tuple[str, ...]
    newer_than: Path
    """A file written when the job started: an older match came with the repository and proves nothing."""


def collect(request: Request) -> Found:
    """Find and hash the evidence of every variant.

    Raises:
        AdapterError: The pattern leaves the tree, or a file is too large to send.
    """
    if not request.pattern:
        return Found()
    found: list[Evidence] = []
    files: dict[str, Path] = {}
    missing = []
    for variant in request.variants or ("",):
        matches = list(_matches(request, variant))
        for path in matches:
            item = _describe(path, request.tree, variant)
            found.append(item)
            files[item.sha256] = path
        if not matches:
            missing.append(variant)
    return Found(tuple(found), files, tuple(missing))


def _matches(request: Request, variant: str) -> Iterator[Path]:
    tree = request.tree.resolve()
    oldest = request.newer_than.stat().st_mtime_ns
    pattern = request.pattern.replace(_VARIANT, glob.escape(variant))
    if (
        Path(pattern).is_absolute()
        or PurePosixPath(pattern).is_absolute()
        or ".." in Path(pattern).parts
        or ".." in PurePosixPath(pattern).parts
    ):
        raise AdapterError(f"the evidence pattern must stay inside the project: {pattern!r}")
    for match in sorted(tree.glob(pattern)):
        path = match.resolve()
        # A link may point outside; only files of the tree are evidence.
        if path.is_relative_to(tree) and path.is_file() and path.stat().st_mtime_ns > oldest:
            yield path


def _describe(path: Path, tree: Path, variant: str) -> Evidence:
    size = path.stat().st_size
    name = path.relative_to(tree.resolve()).as_posix()
    if size > MAX_BYTES:
        raise AdapterError(f"evidence {name} has {size} bytes; the limit is {MAX_BYTES}")
    with path.open("rb") as stream:
        return Evidence(name, variant, hashlib.file_digest(stream, "sha256").hexdigest(), size)
