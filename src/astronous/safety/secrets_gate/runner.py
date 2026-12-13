"""Reads git, files and streams and feeds the gate. All the input and output of a scan lives here."""

import os
import subprocess
import tempfile
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TextIO

from astronous.common.errors import AdapterError, ConfigError
from astronous.safety.secrets_gate.gate import Gate
from astronous.safety.secrets_gate.model import Finding, Report
from astronous.safety.secrets_gate.settings import Settings

STDIN_LABEL = "<stdin>"
GIT_SAFE_OPTIONS = ("--no-color", "--no-ext-diff", "--no-textconv", "-U0")


def check_diff(gate: Gate, worktree: Path, base_ref: str) -> Report:
    """Check what the current branch adds on top of `base_ref`."""
    _refuse_option_like(base_ref)
    return gate.check_patch(_git(worktree, "diff", *GIT_SAFE_OPTIONS, f"{base_ref}...HEAD"))


def check_history(gate: Gate, worktree: Path, base_ref: str) -> Report:
    """Check every commit between `base_ref` and the current branch."""
    _refuse_option_like(base_ref)
    log = _git(worktree, "log", "-p", *GIT_SAFE_OPTIONS, "--format=%x00%H", f"{base_ref}..HEAD")
    return gate.check_history(log)


def check_repo(gate: Gate, root: Path) -> Report:
    """Check the files Git tracks."""
    listing = _git(root, "ls-files", "-z")
    return _check_files(gate, root, "repo", [name for name in listing.split("\0") if name])


def check_folder(gate: Gate, root: Path) -> Report:
    """Check every file under a folder, tracked or not, backups included."""
    return _check_files(gate, root, "folder", list(_walk(root, gate.settings.skip_directories)))


def check_log(gate: Gate, source: TextIO, label: str, clean_output: Path | None = None) -> Report:
    """Check a log line by line; with `clean_output`, also write a masked copy and leave the original alone."""
    findings = gate.scan_name(label)
    with _optional_atomic_writer(clean_output) as sink:
        for number, line in enumerate(source, 1):
            findings += gate.scan_log_line(label, number, line)
            if sink:
                sink.write(gate.mask_line(line).text)
    return gate.conclude("log", findings, 1)


def open_log(path: Path) -> TextIO:
    """Open a log so that bytes that are not UTF-8 survive a round trip."""
    return path.open(encoding="utf-8", errors="surrogateescape", newline="")


def _check_files(gate: Gate, root: Path, mode: str, names: Iterable[str]) -> Report:
    findings: list[Finding] = []
    checked = 0
    for name in names:
        found = _scan_file(gate, root, name)
        if found is not None:
            findings += found
            checked += 1
    return gate.conclude(mode, findings, checked)


def _scan_file(gate: Gate, root: Path, name: str) -> list[Finding] | None:
    """Return the findings of a file, or None when it is not scanned: link, skipped folder, binary, too big."""
    path = root / name
    settings = gate.settings
    if path.is_symlink() or settings.skip_directories.intersection(Path(name).parts):
        return None
    if gate.is_sensitive_name(name):
        return gate.scan_name(name)
    try:
        if not _is_small_text(path, settings):
            return None
        with path.open(encoding="utf-8", errors="replace") as stream:
            return gate.scan_source_lines(name, stream)
    except OSError:
        return None


def _is_small_text(path: Path, settings: Settings) -> bool:
    if not path.is_file() or path.stat().st_size > settings.max_file_bytes:
        return False
    with path.open("rb") as stream:
        return b"\0" not in stream.read(settings.binary_probe_bytes)


def _walk(root: Path, skip_directories: frozenset[str]) -> Iterator[str]:
    for directory, subdirectories, files in os.walk(root, followlinks=False):
        subdirectories[:] = sorted(name for name in subdirectories if name not in skip_directories)
        for name in sorted(files):
            yield (Path(directory) / name).relative_to(root).as_posix()


def _git(worktree: Path, *arguments: str) -> str:
    command = ["git", "-C", str(worktree), "-c", "core.quotepath=off", *arguments]
    try:
        result = subprocess.run(command, capture_output=True, text=True, errors="replace", check=False)
    except OSError as error:
        raise AdapterError(f"git could not be started ({error}); install git and try again") from error
    if result.returncode:
        raise AdapterError(
            f"`git {arguments[0]}` failed in {worktree} (exit {result.returncode}); check the path and the ref"
        )
    return result.stdout


def _refuse_option_like(base_ref: str) -> None:
    if base_ref.startswith("-"):
        raise ConfigError(f"base ref {base_ref!r} looks like a git option; pass a branch, tag or commit")


@contextmanager
def _optional_atomic_writer(path: Path | None) -> Iterator[TextIO | None]:
    if path is None:
        yield None
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", errors="surrogateescape", newline="") as stream:
            yield stream
            stream.flush()
            os.fsync(stream.fileno())
        Path(temporary).replace(path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
