"""Finds which backends work on this machine, by running each one with a harmless command."""

import shutil
import subprocess
import tempfile
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from astronous.common.errors import AstronousError
from astronous.safety.sandbox.bubblewrap import Bubblewrap
from astronous.safety.sandbox.config import Config
from astronous.safety.sandbox.container import Container
from astronous.safety.sandbox.model import Backend, Limits, Mount, Plan, level_of
from astronous.safety.sandbox.plain import Plain
from astronous.safety.sandbox.scope import Scoped
from astronous.safety.sandbox.system import SUPPORTS_SCOPE, backend_problem, base_environment, probe_command

PROBE_SECONDS = 20
PROBE_LIMITS = Limits(
    cpu=1, memory=64 << 20, processes=32, open_files=64, disk=1 << 20, keep_free=0, temporary=1 << 20,
    output=4096, time=PROBE_SECONDS,
)  # fmt: skip
SHOW_CONTROL = (
    "sh",
    "-c",
    'cd "/sys/fs/cgroup$(cut -d: -f3- /proc/self/cgroup)" && head -qn1 memory.max pids.max cpu.max',
)


@dataclass(frozen=True)
class Finding:
    """One backend, and why it cannot be used here. An empty problem means that it works."""

    name: str
    backend: Backend | None
    problem: str = ""


def inspect(config: Config, caller: Mapping[str, str]) -> Iterator[Finding]:
    """Yield every allowed backend, strongest first. Each one is tried only when the caller asks for it."""
    candidates: list[tuple[Backend | None, str, str]] = []
    for name in config.backends:
        candidates += _candidates(name, config, caller)
    candidates.sort(key=lambda candidate: _strength(candidate[0]), reverse=True)
    for backend, name, problem in candidates:
        yield Finding(name, None, problem) if backend is None else _try(backend, caller)


def _strength(backend: Backend | None) -> tuple[int, int]:
    return (level_of(backend.protections), len(backend.protections)) if backend else (-1, 0)


def _candidates(
    name: str, config: Config, caller: Mapping[str, str]
) -> list[tuple[Backend | None, str, str]]:
    problem = backend_problem(name)
    if problem:
        return [(None, name, problem)]
    search = caller.get("PATH")
    scope = shutil.which("systemd-run", path=search) if SUPPORTS_SCOPE else None
    found: list[Backend] = []
    if name == "plain":
        found = [Scoped(Plain(), caller), Plain()] if scope else [Plain()]
    elif name == "bubblewrap":
        program = shutil.which("bwrap", path=search)
        if not program:
            return [(None, name, "bwrap is not installed")]
        found = [Bubblewrap(program, config.toolchain)]
        if scope:
            found.insert(0, Scoped(Bubblewrap(program, config.toolchain, memory_is_limited=True), caller))
    elif not config.container_image:
        return [(None, name, "container.image is not set")]
    else:
        programs = [shutil.which(program, path=search) for program in config.container_programs]
        found = [Container(program, config.container_image, caller) for program in programs if program]
        if not found:
            return [(None, name, f"none of {', '.join(config.container_programs)} is installed")]
    return [(backend, backend.name, "") for backend in found]


def _try(backend: Backend, caller: Mapping[str, str]) -> Finding:
    try:
        if isinstance(backend, Scoped):
            lines = _probe(Scoped(Plain(), caller), SHOW_CONTROL, caller).split()
            if len(lines) != 4 or "max" in lines[:3]:
                return Finding(
                    backend.name, None, "systemd does not control memory, processes and cpu for this user"
                )
        _probe(backend, probe_command(isinstance(backend, Container)), caller)
    except (OSError, subprocess.SubprocessError, AstronousError) as error:
        return Finding(backend.name, None, str(error))
    return Finding(backend.name, backend)


def _probe(backend: Backend, command: tuple[str, ...], caller: Mapping[str, str]) -> str:
    with run_folder() as folder:
        workspace = folder / "workspace"
        workspace.mkdir()
        path = {"PATH": caller.get("PATH", "/usr/bin:/bin")}
        mounts = (Mount(workspace, workspace, False),)
        plan = Plan(f"probe-{folder.name[-8:]}", folder, command, workspace, mounts, path, PROBE_LIMITS, None)
        launch = backend.launch(plan)
        try:
            answer = subprocess.run(
                launch.argv,
                env=base_environment(launch.environment),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=PROBE_SECONDS,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
        finally:
            backend.end(plan)
    if answer.returncode:
        reason = answer.stderr.strip().splitlines()
        raise OSError(reason[-1][:200] if reason else f"exit code {answer.returncode}")
    return answer.stdout


@contextmanager
def run_folder() -> Iterator[Path]:
    """Private folder of one run. Its path is short: a Unix socket allows about 100 characters."""
    with tempfile.TemporaryDirectory(prefix="astronous-sandbox-", ignore_cleanup_errors=True) as name:
        yield Path(name).resolve()
