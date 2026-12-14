"""What every command receives and returns."""

import argparse
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from astronous.common.clock import Clock
from astronous.config import FILE_NAME


@dataclass(frozen=True)
class Context:
    home: Path
    options: argparse.Namespace
    clock: Clock

    @property
    def configuration_file(self) -> Path:
        return self.home / FILE_NAME


@dataclass(frozen=True)
class Answer:
    data: Mapping[str, Any]
    """For `--json`, so that a script never has to read the text."""
    text: str
