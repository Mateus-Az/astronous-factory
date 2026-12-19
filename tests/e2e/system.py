"""What the end-to-end tests do differently on Windows and on Linux. No scene asks which system runs."""

import os
import re
import signal
import stat
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

if sys.platform == "win32":
    from astronous.common.processes import kill_pid, start_time

    _SYSTEM_VARIABLES = (
        "SYSTEMROOT",
        "SYSTEMDRIVE",
        "WINDIR",
        "COMSPEC",
        "PATHEXT",
        "PROGRAMFILES",
        "PROGRAMDATA",
    )
    _TICKS_PER_S = 10_000_000
    _UNIX_EPOCH_S = 11_644_473_600
    """Windows counts the start of a process from 1601."""
    _EVERYBODY = "*S-1-1-0"

    def person_environment(home: Path) -> dict[str, str]:
        """The variables Windows gives every program, for a person whose folder is `home`."""
        kept = {name: os.environ[name] for name in ("PATH", *_SYSTEM_VARIABLES) if name in os.environ}
        places = {
            "APPDATA": home / "AppData/Roaming",
            "LOCALAPPDATA": home / "AppData/Local",
            "TEMP": home / "AppData/Local/Temp",
        }
        for place in places.values():
            place.mkdir(parents=True, exist_ok=True)
        own = {name: str(place) for name, place in places.items()}
        return {**kept, **own, "TMP": own["TEMP"], "USERPROFILE": str(home), "USERNAME": "person"}

    def posix_paths(printed: str, home: Path) -> str:
        """Write the paths below `home` with `/`, as a page that was made on Linux shows them."""
        place = re.compile(re.escape(str(home)) + r"[^\s:]*")
        return place.sub(lambda path: path[0].replace("\\", "/"), printed)

    def is_alive(pid: int) -> bool:
        return start_time(pid) != ""

    def end_agent(pid: int, record: Path, folder: Path) -> None:
        """End the agent that wrote `record`. Its number is still its own when the process is older than the file."""
        started = start_time(pid)
        if started and int(started) / _TICKS_PER_S - _UNIX_EPOCH_S < record.stat().st_mtime:
            kill_pid(pid)

    @contextmanager
    def no_new_files(folder: Path) -> Iterator[None]:
        """Refuse every new file in this folder, also to an administrator."""
        _change_access(folder, "/deny", f"{_EVERYBODY}:(WD,AD)")
        try:
            yield
        finally:
            _change_access(folder, "/remove:d", _EVERYBODY)

    def _change_access(folder: Path, *change: str) -> None:
        subprocess.run(["icacls", str(folder), *change], check=True, capture_output=True)

else:

    def person_environment(home: Path) -> dict[str, str]:
        """What a login gives a person whose folder is `home`."""
        known = {name: os.environ[name] for name in ("PATH", "LANG", "TMPDIR") if name in os.environ}
        return {**known, "HOME": str(home)}

    def posix_paths(printed: str, home: Path) -> str:
        """Return the text as it is: paths are written with `/` here."""
        return printed

    def is_alive(pid: int) -> bool:
        return Path("/proc", str(pid)).exists()

    def end_agent(pid: int, record: Path, folder: Path) -> None:
        """End the agent that wrote `record`. Its number is still its own when its environment names `folder`."""
        try:
            is_ours = str(folder).encode() in Path(f"/proc/{pid}/environ").read_bytes()
        except OSError:
            return
        if is_ours:
            os.kill(pid, signal.SIGKILL)

    @contextmanager
    def no_new_files(folder: Path) -> Iterator[None]:
        """Refuse every new file in this folder."""
        mode = stat.S_IMODE(folder.stat().st_mode)
        folder.chmod(0o500)
        try:
            yield
        finally:
            folder.chmod(mode)
