"""Atomic and locked file access for state that must survive a crash."""

import codecs
import json
import os
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, TypeVar

import yaml

from astronous.common.access import held_by_another
from astronous.common.errors import ConfigError, StateError
from astronous.common.locks import lock

_HELD_S = 2.0
"""How long to wait for another program to close a file; a scanner or a reader holds it for milliseconds."""
_LONGEST_PAUSE_S = 0.02
UTF16_MARKS = (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)
_Result = TypeVar("_Result")


class _UniqueKeyLoader(yaml.SafeLoader):
    """SafeLoader that refuses a key written twice in one mapping: the later one would silently win."""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
        seen: set[tuple[str, str]] = set()
        for key_node, _ in node.value:
            if not isinstance(key_node, yaml.ScalarNode) or key_node.tag == "tag:yaml.org,2002:merge":
                continue
            identity = (key_node.tag, key_node.value)
            if identity in seen:
                raise yaml.constructor.ConstructorError(
                    None, None, f"the key {key_node.value!r} is written twice", key_node.start_mark
                )
            seen.add(identity)
        return super().construct_mapping(node, deep)


def write_text(path: Path, text: str) -> None:
    """Replace a file in one step: readers see the old content or the new, never half of it.

    Raises:
        PermissionError: Another program kept the file open, on Windows, or the folder does not allow the change.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        once_free(lambda: Path(temporary).replace(path), "replace", path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def write_json(path: Path, value: Any) -> None:
    try:
        text = json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
    except (TypeError, ValueError) as error:
        raise StateError(f"cannot write {path} as JSON ({error}); the last good file is kept") from error
    write_text(path, text + "\n")


def read_json(path: Path, default: Any = None) -> Any:
    """Return the stored value, or `default` when the file does not exist.

    Raises:
        StateError: The file exists and is not valid JSON. Corrupt state is never read as empty.
    """
    try:
        text = once_free(lambda: path.read_text(encoding="utf-8"), "read", path)
        return json.loads(text, parse_constant=_no_constant, object_pairs_hook=_unique_object)
    except FileNotFoundError:
        return default
    except (ValueError, RecursionError) as error:
        raise StateError(
            f"{path} is not valid JSON ({error}); restore it from a backup or remove it"
        ) from error


def read_yaml(path: Path, default: Any = None) -> Any:
    """Return the parsed configuration, or `default` when the file does not exist."""
    try:
        text = once_free(lambda: path.read_text(encoding="utf-8"), "read", path)
        return yaml.load(text, _UniqueKeyLoader)  # noqa: S506 - a SafeLoader
    except FileNotFoundError:
        return default
    except (yaml.YAMLError, ValueError, RecursionError) as error:
        raise ConfigError(f"{path} is not valid YAML: {error}") from error
    except OSError as error:
        raise ConfigError(f"{path} could not be read: {error}") from error


def once_free(action: Callable[[], _Result], verb: str, path: Path) -> _Result:
    """Act on a file, again for a moment while another program holds it open: Windows then reads and replaces nothing.

    Args:
        verb: What `action` does to `path`, for the message.

    Raises:
        PermissionError: It was still refused at the end.
    """
    deadline, pause = time.monotonic() + _HELD_S, 0.001
    while True:
        try:
            return action()
        except OSError as error:
            if not held_by_another(error):
                raise
            if time.monotonic() >= deadline:
                reason = f"cannot {verb} {path}: another program holds it open, or it is not allowed"
                raise PermissionError(error.errno, reason, str(path)) from error
        time.sleep(pause)
        pause = min(pause * 2, _LONGEST_PAUSE_S)


def decode_written(content: bytes, errors: str = "strict") -> str:
    """Read a text that a person or a shell wrote. Windows PowerShell 5 writes UTF-16, and Notepad may put a mark first.

    Raises:
        UnicodeDecodeError: It is neither UTF-8 nor marked as UTF-16.
    """
    return content.decode("utf-16" if content.startswith(UTF16_MARKS) else "utf-8-sig", errors)


def _no_constant(token: str) -> Any:
    raise ValueError(f"{token} is not a JSON number")


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("a key is written twice in one object")
    return result


def append_line(path: Path, line: str) -> None:
    """Append one record to a journal; concurrent writers never interleave."""
    path.parent.mkdir(parents=True, exist_ok=True)
    record = memoryview((line.rstrip("\n") + "\n").encode("utf-8"))
    with path.open("ab", buffering=0) as stream:
        lock(stream)
        start = stream.seek(0, os.SEEK_END)
        remaining = record
        try:
            while remaining:
                written = stream.write(remaining)
                if not written:
                    raise OSError(f"cannot append to {path}; check free disk space")
                remaining = remaining[written:]
        except OSError:
            if len(remaining) < len(record):
                stream.truncate(start)  # the next record must not follow a fragment
            raise


@contextmanager
def exclusive_lock(path: Path) -> Iterator[None]:
    """Hold an exclusive lock for the block. The kernel releases it if the process dies."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as stream:
        lock(stream)
        yield
