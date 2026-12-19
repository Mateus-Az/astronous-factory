"""One version of the project on disk: read a file of it, or run a command in it."""

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from astronous.common.paths import spellings
from astronous.common.trees import long_form
from astronous.quality.findings.process import Limits, run_program

PASSED, FAILED, UNKNOWN, FORBIDDEN = "passed", "failed", "unknown", "forbidden"
_CANNOT_RUN = frozenset({126, 127, -9})
"""Not executable, not found, or killed from outside (usually for memory): the machine failed, not the code."""

CommandPolicy = Callable[[Sequence[str], Path], str]
"""Returns why a command must not run in a folder, or an empty text."""

_NOISE = (
    (re.compile(r"0x[0-9a-fA-F]+"), "0x"),
    (re.compile(r"\b\d+(\.\d+)?\s?(ms|s|sec|seconds)\b"), "TIME"),
    (re.compile(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(\.\d+)?"), "TIME"),
    (re.compile(r"\bline \d+|(?<=\w):\d+(?=[:\s])"), "LINE"),
)


@dataclass(frozen=True)
class Run:
    """`trace` is the output without what changes between two equal runs: folder, times, addresses, lines."""

    result: str
    trace: str


class Tree(Protocol):
    def read(self, path: str) -> str | None:
        """Return the text of a project file, or None when the project has no such readable file."""

    def run(self, argv: Sequence[str]) -> Run: ...


@dataclass(frozen=True)
class FolderTree:
    folder: Path
    environ: Mapping[str, str]
    limits: Limits
    max_file_bytes: int
    policy: CommandPolicy
    wrap: tuple[str, ...] = ()
    """Put before a command that may run, such as a sandbox."""

    def read(self, path: str) -> str | None:
        root = self.folder.resolve()
        try:
            target = (root / path).resolve()
            # A link may leave the project; what is outside is neither its code nor its rule.
            if not target.is_relative_to(root) or not long_form(target).is_file():
                return None
            with long_form(target).open("rb") as stream:
                return stream.read(self.max_file_bytes).decode("utf-8", "replace")
        except (OSError, ValueError):
            return None

    def run(self, argv: Sequence[str]) -> Run:
        reason = self.policy(argv, self.folder)
        if reason:
            return Run(FORBIDDEN, reason)
        finished = run_program((*self.wrap, *argv), self.folder, self.environ, self.limits)
        if finished.code is None or finished.code in _CANNOT_RUN:
            return Run(UNKNOWN, finished.output.strip()[-300:] or f"it ended with {finished.code}")
        if finished.code == 0:
            return Run(PASSED, "")
        return Run(FAILED, f"exit {finished.code}\n{self._without_noise(finished.output)}")

    def _without_noise(self, output: str) -> str:
        for folder in (str(self.folder), str(self.folder.resolve())):
            for spelled in spellings(folder):
                output = output.replace(spelled, "")
        for pattern, replacement in _NOISE:
            output = pattern.sub(replacement, output)
        return output.strip()
