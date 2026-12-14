"""Values that cross the module boundary."""

from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Request:
    """What the caller knows about the output it hands over."""

    exit_code: int | None = None
    label: str = "cmd"
    scope: str = ""
    log_dir: Path | None = None
    log_file: Path | None = None
    raw: bool = False


@dataclass(frozen=True)
class Digest:
    """The text to show, and the facts about the output it stands for."""

    text: str
    shortened: bool
    exit_code: int | None
    total_lines: int
    total_bytes: int
    log_path: Path | None = None
    errors_in_omitted: int = 0
    errors_shown: int = 0
    earlier_occurrences: int = 0
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "shortened": self.shortened,
            "exit_code": self.exit_code,
            "total_lines": self.total_lines,
            "total_bytes": self.total_bytes,
            "log_path": str(self.log_path) if self.log_path else None,
            "errors_in_omitted": self.errors_in_omitted,
            "errors_shown": self.errors_shown,
            "earlier_occurrences": self.earlier_occurrences,
            "warnings": list(self.warnings),
            "text": self.text,
        }
