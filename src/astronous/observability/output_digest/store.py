"""Files of output_digest: the full output, and the index. Every write is atomic or an append under a lock."""

import os
import re
import tempfile
from pathlib import Path

from astronous.common.files import append_line

_FORBIDDEN_CHARS = re.compile(r"[^A-Za-z0-9._-]")


def safe_name(value: str, fallback: str, max_chars: int) -> str:
    """Keep letters, digits, dot, dash and underscore; a name never starts with a dot, so it cannot climb out of its folder."""
    return _FORBIDDEN_CHARS.sub("", value).lstrip(".")[:max_chars] or fallback


def write_replacing(path: Path, data: bytes) -> Path:
    """Write `data` to `path` in one step: readers see the old file or the new, never half of it."""
    staged = _stage(path.parent, data)
    try:
        staged.replace(path)
    finally:
        staged.unlink(missing_ok=True)
    return path


def write_unique(directory: Path, filename: str, data: bytes) -> Path:
    """Write `data` to a new file named like `filename`, adding `-1`, `-2`... when the name is taken. Returns the path used."""
    staged = _stage(directory, data)
    stem, suffix = Path(filename).stem, Path(filename).suffix
    attempt = 0
    try:
        while True:
            target = directory / (filename if attempt == 0 else f"{stem}-{attempt}{suffix}")
            try:
                os.link(staged, target)
            except FileExistsError:
                attempt += 1
                continue
            return target
    finally:
        staged.unlink(missing_ok=True)


def append_record(index: Path, line: str) -> None:
    append_line(index, line)


def read_tail(path: Path, max_bytes: int) -> bytes:
    """Return the last `max_bytes` of a file; a missing file is empty."""
    try:
        with path.open("rb") as stream:
            size = stream.seek(0, os.SEEK_END)
            stream.seek(max(0, size - max_bytes))
            return stream.read()
    except FileNotFoundError:
        return b""


def _stage(directory: Path, data: bytes) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(dir=directory, prefix=".output_digest.")
    staged = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        staged.unlink(missing_ok=True)
        raise
    return staged
