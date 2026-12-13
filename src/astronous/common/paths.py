"""Where the factory keeps its data. Nothing essential lives in a temporary directory."""

import os
from collections.abc import Mapping
from pathlib import Path


def home(environ: Mapping[str, str] = os.environ) -> Path:
    """Return the data directory: `$ASTRONOUS_HOME`, or `~/.astronous`."""
    return Path(environ.get("ASTRONOUS_HOME") or Path.home() / ".astronous")


def config_path(module: str, environ: Mapping[str, str] = os.environ) -> Path:
    """Return the user's configuration file for a module."""
    return home(environ) / "config" / f"{module}.yaml"
