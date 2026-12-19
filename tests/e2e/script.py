"""The folder through which a test tells the scripted agents what to play, and learns what they did."""

import json
import os
import signal
from pathlib import Path

from tests.e2e.projects import Json

APPROVE: Json = {"verdict": "APPROVE"}


class Script:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        for name in ("plays", "signals", "starts"):
            (folder / name).mkdir(parents=True)

    def write(self, request: str, plays: dict[str, list[Json]]) -> None:
        """Set what each role plays, one play per start. A reviewer without a play approves."""
        (self.folder / "plays" / f"{request}.json").write_text(json.dumps({"code": [APPROVE], **plays}))

    def requests(self) -> list[str]:
        return sorted(path.stem for path in (self.folder / "plays").glob("*.json"))

    def signal(self, name: str) -> None:
        """Let the plays that wait for this go on."""
        (self.folder / "signals" / name).touch()

    def starts(self, request: str, role: str) -> list[Json]:
        """Every time an agent was started in this role, in order."""
        found = (self.folder / "starts").glob(f"{request}.{role}.*.json")
        ordered = sorted(found, key=lambda path: int(path.name.split(".")[-2]))
        return [json.loads(path.read_text() or "{}") for path in ordered]

    def end_agents(self) -> None:
        for path in (self.folder / "starts").glob("*.json"):
            text = path.read_text()
            pid = int(json.loads(text)["pid"]) if text else 0
            if pid and self._is_mine(pid):
                os.kill(pid, signal.SIGKILL)

    def _is_mine(self, pid: int) -> bool:
        """A number may belong to another process by now; the environment of ours names this folder."""
        try:
            return str(self.folder).encode() in Path(f"/proc/{pid}/environ").read_bytes()
        except OSError:
            return False
