"""The environment and the command prefix every job starts with. Pure."""

from collections.abc import Mapping

from astronous.adapters.model import Assignment, render
from astronous.common.commands import PERSON_VARIABLES, SYSTEM_VARIABLES

_PASSED_ON = (
    ("PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "TERM", "TMPDIR")
    # `systemd-run --user`, the usual `wrap`, cannot reach its manager without these two.
    + ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")
    + SYSTEM_VARIABLES
    + PERSON_VARIABLES
)


def allowed(environ: Mapping[str, str]) -> dict[str, str]:
    """Keep only a known list: whatever else the worker has, secrets included, never reaches a job."""
    return {name: environ[name] for name in _PASSED_ON if name in environ}


def wrapped(command: tuple[str, ...], assignment: Assignment) -> tuple[str, ...]:
    """Put the machine's `wrap` in front of a command.

    Raises:
        AdapterError: The prefix limits memory and the job does not say how much it uses.
    """
    memory = str(assignment.memory) if assignment.memory else ""
    return render(assignment.wrap, {"memory": memory}) + command
