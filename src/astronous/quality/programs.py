"""What the checks share when they run an outside program: the variables it sees and the signals that stop it."""

import signal
import sys
from collections.abc import Iterable, Mapping

from astronous.common.commands import PERSON_VARIABLES, SYSTEM_VARIABLES

if sys.platform == "win32":
    STOP_SIGNALS = (signal.SIGTERM, signal.SIGBREAK)
    """Signals that ask this process to stop. Windows delivers only the second one, from Ctrl+Break."""
else:
    STOP_SIGNALS = (signal.SIGTERM,)
    """Signals that ask this process to stop."""


def visible_variables(names: Iterable[str], environ: Mapping[str, str]) -> dict[str, str]:
    """Return the named variables that exist, with those Windows needs. `HOME` also brings its names on Windows."""
    asked = [*names, *SYSTEM_VARIABLES]
    if "HOME" in asked:
        asked += PERSON_VARIABLES
    return {name: environ[name] for name in asked if name in environ}
