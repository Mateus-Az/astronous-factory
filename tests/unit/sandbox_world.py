"""A temporary world for sandbox tests: a workspace, a secret beside it, small limits and the real backends."""

import functools
import io
import os
import tempfile
import time
import unittest
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from astronous.safety.sandbox import Evidence, Level, Sandbox, Streams, Task, load_config
from astronous.safety.sandbox.config import Config
from astronous.safety.sandbox.machine import Finding, inspect
from astronous.safety.sandbox.model import Limits, level_of

MEGABYTE = 1 << 20
SMALL = Limits(
    cpu=1, memory=96 * MEGABYTE, processes=40, open_files=64, disk=4 * MEGABYTE, keep_free=0,
    temporary=2 * MEGABYTE, output=MEGABYTE, time=15,
)  # fmt: skip
IMAGE = os.environ.get("ASTRONOUS_TEST_IMAGE")
"""An image with sh, git and python3 that is already on the machine. Without it the container is not tested."""


def small_config(**changes: Any) -> Config:
    config = load_config()
    roles = {name: replace(role, limits=SMALL) for name, role in config.roles.items()}
    return replace(config, minimum=Level.PLAIN, container_image=IMAGE, roles=roles, **changes)


@functools.cache
def working_backends() -> tuple[Finding, ...]:
    return tuple(finding for finding in inspect(small_config(), os.environ) if finding.backend)


def strong_backends(level: Level = Level.ISOLATED) -> tuple[Finding, ...]:
    return tuple(
        finding
        for finding in working_backends()
        if finding.backend and level_of(finding.backend.protections) >= level
    )


@dataclass(frozen=True)
class Result:
    evidence: Evidence
    output: str
    errors: str


class SandboxTestCase(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.secret = self.root / "secret.txt"
        self.secret.write_text("the-secret-value", encoding="utf-8")

    def each_strong_backend(self, level: Level = Level.ISOLATED) -> Sequence[Finding]:
        found = strong_backends(level)
        if not found:
            self.skipTest(f"no {level.label} backend works on this machine")
        return found

    def run_in(
        self,
        finding: Finding,
        *command: str,
        role: str = "builder",
        limits: dict[str, Any] | None = None,
        caller: dict[str, str] | None = None,
        **task: Any,
    ) -> Result:
        config = small_config()
        changed = replace(config.roles[role], limits=replace(SMALL, **(limits or {})))
        config = replace(config, roles={**config.roles, role: changed})
        sandbox = Sandbox(config, {**os.environ, **(caller or {})}, [finding])
        output, errors = io.BytesIO(), io.BytesIO()
        workspace = task.pop("workspace", self.workspace)
        evidence = sandbox.run(Task(role, workspace, command, **task), Streams(output, errors))
        return Result(evidence, output.getvalue().decode(), errors.getvalue().decode())

    def assert_still(self, beat: Path) -> None:
        """A process that is alive rewrites its beat many times in this interval."""
        self.assertTrue(beat.exists(), "the background process never started")
        time.sleep(0.1)
        before = beat.stat().st_mtime_ns
        time.sleep(0.4)
        self.assertEqual(before, beat.stat().st_mtime_ns, "a process survived the sandbox")
