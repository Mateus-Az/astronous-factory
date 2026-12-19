"""Reads git, files and streams and feeds the gate. All the input and output of a scan lives here."""

import os
import subprocess
import tempfile
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import IO, TextIO

from astronous.common.errors import AdapterError, ConfigError
from astronous.common.files import UTF16_MARKS
from astronous.common.paths import with_slashes
from astronous.common.trees import long_form
from astronous.safety.secrets_gate.gate import Gate
from astronous.safety.secrets_gate.model import Finding, Report

STDIN_LABEL = "<stdin>"
DIFF_OPTIONS = (
    *("--no-color", "--no-ext-diff", "--no-textconv", "-U0"),
    *("--text", "--src-prefix=a/", "--dst-prefix=b/"),
)
"""Make the diff the same on every machine and whatever the branch says: without `--text`, one line in `.gitattributes`
hides the content of any file."""

HISTORY_OPTIONS = ("-p", "--cc", *DIFF_OPTIONS, "--format=%x00%H")
"""`--cc` also shows what a merge commit adds by itself; Git leaves merges out by default."""


def check_diff(gate: Gate, worktree: Path, base_ref: str) -> Report:
    """Check what the current branch adds on top of `base_ref`."""
    _refuse_option_like(base_ref)
    with _git_lines(worktree, "diff", *DIFF_OPTIONS, f"{base_ref}...HEAD", "--") as lines:
        return gate.check_patch_lines(lines)


def check_history(gate: Gate, worktree: Path, base_ref: str) -> Report:
    """Check every commit between `base_ref` and the current branch."""
    _refuse_option_like(base_ref)
    with _git_lines(worktree, "log", *HISTORY_OPTIONS, f"{base_ref}..HEAD", "--") as lines:
        return gate.check_history_lines(lines)


def check_repo(gate: Gate, root: Path) -> Report:
    """Check the files Git tracks, except in `skip_directories`."""
    with _git_output(root, "ls-files", "-z") as stream:
        names = [os.fsdecode(name) for name in stream.read().split(b"\0") if name]
    skipped = gate.settings.skip_directories
    return _check_files(
        gate, root, "repo", [name for name in names if not skipped.intersection(name.split("/"))]
    )


def check_folder(gate: Gate, root: Path) -> Report:
    """Check every file under a folder, tracked or not, backups included.

    Raises:
        ConfigError: `root` is not a folder. A mistyped path is never a clean scan.
    """
    if not root.is_dir():
        raise ConfigError(f"{root} is not a folder; pass the folder to scan")
    return _check_files(gate, root, "folder", list(_walk(root, gate.settings.skip_directories)))


def check_log(gate: Gate, source: TextIO, label: str, clean_output: Path | None = None) -> Report:
    """Check a log line by line; with `clean_output`, also write a masked copy and leave the original alone."""
    label = with_slashes(label)
    findings = gate.scan_name(label)
    masker = gate.masker()
    with _optional_atomic_writer(clean_output) as sink:

        def copied() -> Iterator[str]:
            for line in source:
                if sink:
                    sink.write(masker.mask(line).text)
                yield line

        findings += gate.scan_log_lines(label, copied())
    return gate.conclude("log", findings, 1)


def open_log(path: Path) -> TextIO:
    """Open a log so that bytes that are not UTF-8 survive a round trip."""
    with path.open("rb") as stream:
        is_utf16 = stream.read(2).startswith(UTF16_MARKS)
    # Windows PowerShell 5 writes UTF-16 when the output of a program goes to a file.
    return path.open(encoding="utf-16" if is_utf16 else "utf-8", errors="surrogateescape", newline="")


def _check_files(gate: Gate, root: Path, mode: str, names: Iterable[str]) -> Report:
    findings: list[Finding] = []
    too_big: list[str] = []
    checked = 0
    root = long_form(root)
    for name in names:
        path = root / name
        try:
            if path.is_symlink():
                continue
            if gate.is_sensitive_name(name):
                findings += gate.scan_name(name)
            elif not path.is_file():
                continue
            elif path.stat().st_size > gate.settings.max_file_bytes:
                too_big.append(name)
                continue
            else:
                encoding = _text_encoding(path, gate.settings.binary_probe_bytes)
                if encoding is None:
                    continue
                with path.open(encoding=encoding, errors="replace") as stream:
                    findings += gate.scan_source_lines(name, stream)
        except FileNotFoundError:
            continue
        except OSError as error:
            raise _unreadable(error) from error
        checked += 1
    return gate.conclude(mode, findings, checked, too_big)


def _text_encoding(path: Path, probe_bytes: int) -> str | None:
    """Return how to read the file, or `None` for a binary one."""
    with path.open("rb") as stream:
        start = stream.read(probe_bytes)
    if start.startswith(UTF16_MARKS):
        return "utf-16"
    return None if b"\0" in start else "utf-8"


def _walk(root: Path, skip_directories: frozenset[str]) -> Iterator[str]:
    for directory, subdirectories, files in os.walk(root, followlinks=False, onerror=_stop_the_walk):
        subdirectories[:] = sorted(name for name in subdirectories if name not in skip_directories)
        for name in sorted(files):
            yield (Path(directory) / name).relative_to(root).as_posix()


def _stop_the_walk(error: OSError) -> None:
    if not isinstance(error, FileNotFoundError):
        raise _unreadable(error) from error


def _unreadable(error: OSError) -> AdapterError:
    """A file that cannot be read may hold a secret, so the scan has no answer instead of a clean one."""
    return AdapterError(
        f"{error.filename} cannot be read ({error.strerror}); fix its permissions or add its folder to skip_directories"
    )


@contextmanager
def _git_lines(worktree: Path, *arguments: str) -> Iterator[Iterator[str]]:
    """Give the output line by line. Only a line feed ends a line: a carriage return may be inside an added one."""
    with _git_output(worktree, *arguments) as stream:
        yield (raw.rstrip(b"\n").decode("utf-8", "replace") for raw in stream)


@contextmanager
def _git_output(worktree: Path, *arguments: str) -> Iterator[IO[bytes]]:
    """Run git and give its output as a stream, so that the size of a history does not matter.

    Raises:
        AdapterError: git could not be started or failed; what was read so far must not be trusted.
    """
    command = [
        "git",
        "-C",
        str(worktree),
        "-c",
        "core.quotepath=off",
        "-c",
        "core.fsmonitor=false",
        *arguments,
    ]
    # A variable such as GIT_DIR, set inside a hook, would answer about another repository.
    environment = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith("GIT_") or name.startswith("GIT_CONFIG")
    }
    try:
        process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=environment,
        )
    except OSError as error:
        raise AdapterError(f"git could not be started ({error}); install git and try again") from error
    assert process.stdout is not None
    try:
        with process.stdout:
            yield process.stdout
            process.stdout.read()
    except BaseException:
        process.kill()
        raise
    finally:
        status = process.wait()
    if status:
        raise AdapterError(
            f"`git {arguments[0]}` failed in {worktree} (exit {status}); check the path and the ref"
        )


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
