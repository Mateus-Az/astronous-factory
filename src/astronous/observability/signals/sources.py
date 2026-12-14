"""Where facts come from. A source is a port: anything with `name` and `read()` works."""

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from astronous.common.errors import AdapterError, StateError
from astronous.observability.bounded_process import run_bounded


class Source(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def every_s(self) -> float: ...

    def read(self) -> str:
        """Return the raw text with the facts: a JSON list, an object with `facts`, or one object per line."""


@dataclass(frozen=True)
class CommandSource:
    """Any program that prints JSON. Run without a shell; late or too long output is an error, not a partial read."""

    name: str
    argv: Sequence[str]
    every_s: float
    timeout_s: float
    max_bytes: int

    def read(self) -> str:
        outcome = run_bounded(self.argv, timeout_s=self.timeout_s, max_output_bytes=self.max_bytes)
        if outcome.timed_out:
            raise AdapterError(f"source {self.name} took longer than {self.timeout_s:g} s")
        if outcome.too_long:
            raise StateError(f"source {self.name} printed more than {self.max_bytes} bytes")
        if outcome.exit_code != 0:
            raise AdapterError(f"source {self.name} exited with code {outcome.exit_code}")
        return outcome.output.decode("utf-8", errors="replace")


@dataclass(frozen=True)
class FileSource:
    """A file another program keeps up to date. A missing file means no facts."""

    name: str
    path: Path
    every_s: float
    max_bytes: int

    def read(self) -> str:
        try:
            with self.path.open("rb") as stream:
                data = stream.read(self.max_bytes + 1)
        except FileNotFoundError:
            return ""
        except OSError as error:
            raise AdapterError(f"source {self.name} cannot read {self.path}: {error.strerror}") from error
        if len(data) > self.max_bytes:
            raise StateError(f"source {self.name}: {self.path} is larger than {self.max_bytes} bytes")
        return data.decode("utf-8", errors="replace")
