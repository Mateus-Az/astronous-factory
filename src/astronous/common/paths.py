"""Where the factory keeps its data. Nothing essential lives in a temporary directory."""

import os
import sys
from collections.abc import Mapping
from pathlib import Path

_PACKAGES = Path(__file__).parents[2]


def own_command(module: str) -> tuple[str, ...]:
    """Return how to run a module of this installation from any environment, also from a checkout nobody installed.

    `-P` keeps the folder where it starts out of the module path, where a project could hide another package.
    """
    return ("env", f"PYTHONPATH={_PACKAGES}", sys.executable, "-P", "-m", f"astronous.{module}")


def home(environ: Mapping[str, str] = os.environ) -> Path:
    """Return the data directory: `$ASTRONOUS_HOME`, or `~/.astronous`."""
    return Path(environ.get("ASTRONOUS_HOME") or Path.home() / ".astronous")


def config_path(module: str, environ: Mapping[str, str] = os.environ) -> Path:
    """Return the user's configuration file for a module."""
    return home(environ) / "config" / f"{module}.yaml"
