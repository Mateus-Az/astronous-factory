"""Runs a command in a container made from an image that is already on the machine."""

import subprocess
from collections.abc import Mapping
from pathlib import Path

from astronous.safety.sandbox.bubblewrap import INSIDE, RELAY
from astronous.safety.sandbox.errors import SandboxError
from astronous.safety.sandbox.model import CONTROL, ISOLATION, SANDBOX_HOME, Launch, Plan, Protection, Stop
from astronous.safety.sandbox.system import container_path, container_user_args

CLIENT_VARIABLES = (
    "PATH",
    "HOME",
    "XDG_RUNTIME_DIR",
    "DBUS_SESSION_BUS_ADDRESS",
    "DOCKER_HOST",
    "CONTAINER_HOST",
    "DOCKER_CONFIG",
    "USERPROFILE",
    "APPDATA",
    "LOCALAPPDATA",
    "SYSTEMROOT",
    "TEMP",
    "TMP",
)
ANSWER_SECONDS = 30.0
LATE_SECONDS = 60


class Container:
    def __init__(self, program: str, image: str, caller: Mapping[str, str]) -> None:
        self._program = program
        self._image = image
        self._client = {name: caller[name] for name in CLIENT_VARIABLES if name in caller}
        self.name = Path(program).stem.lower()
        self._is_podman = self.name == "podman"
        self.protections = ISOLATION | CONTROL | ({Protection.CRASH} if self._is_podman else frozenset())

    def launch(self, plan: Plan) -> Launch:
        limits = plan.limits
        argv = [self._program, "run", "--rm", "--interactive", "--pull=never", f"--name={_name(plan)}"]
        argv += ["--network=none", "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges"]
        # LIMIT: SELinux separation is off, because relabelling the files of the owner would be worse.
        argv += ["--security-opt=label=disable", *container_user_args(self._is_podman), "--entrypoint="]
        if self._is_podman:
            argv += [f"--timeout={int(limits.time) + LATE_SECONDS}"]
        argv += [f"--cpus={limits.cpu}", f"--memory={limits.memory}", f"--memory-swap={limits.memory}"]
        argv += [f"--pids-limit={limits.processes}", f"--shm-size={limits.temporary}", "--ulimit=core=0"]
        argv += [f"--ulimit=nofile={limits.open_files}", f"--ulimit=fsize={limits.disk}"]
        argv += [
            f"--tmpfs={folder}:size={limits.temporary},mode=1777"
            for folder in ("/tmp", SANDBOX_HOME.as_posix())
        ]
        argv += [_bind(mount.source, container_path(mount.target), mount.writable) for mount in plan.mounts]
        command = plan.command
        if plan.gate:
            relay_inside = (INSIDE / "relay.py").as_posix()
            gate_inside = (INSIDE / "gate").as_posix()
            argv += [_bind(RELAY, relay_inside, False), _bind(plan.gate, gate_inside, False)]
            command = ("python3", "-I", "-S", relay_inside, gate_inside, *command)
        argv += [
            f"--env-file={self._write_environment(plan)}",
            f"--workdir={container_path(plan.workspace)}",
            self._image,
        ]
        return Launch((*argv, *command), self._client)

    def end(self, plan: Plan) -> Stop | None:
        at_once = ["--time=0"] if self._is_podman else []
        try:
            subprocess.run(
                [self._program, "rm", "--force", *at_once, _name(plan)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=self._client,
                timeout=ANSWER_SECONDS,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise SandboxError(f"cannot confirm that the container {_name(plan)} ended: {error}") from error
        return None

    def _write_environment(self, plan: Plan) -> Path:
        """Pass variables in a private file: arguments are visible to every user of the machine."""
        environment = {"HOME": SANDBOX_HOME.as_posix(), "TMPDIR": "/tmp", **plan.environment}
        environment.pop("PATH", None)
        broken = sorted(name for name, value in environment.items() if "\n" in value)
        if broken:
            raise SandboxError(
                f"a container cannot receive a variable with a line break: {', '.join(broken)}"
            )
        path = plan.folder / "environment"
        path.write_text("".join(f"{name}={value}\n" for name, value in environment.items()), encoding="utf-8")
        return path


def _name(plan: Plan) -> str:
    return f"astronous-sandbox-{plan.run_id}"


def _bind(source: Path, target: str, writable: bool) -> str:
    if any(mark in f"{source}{target}" for mark in ',"\n'):
        raise SandboxError(
            f"a container cannot mount {target}: its path has a comma, a quote or a line break"
        )
    return f"--mount=type=bind,source={source},target={target}" + ("" if writable else ",readonly")
