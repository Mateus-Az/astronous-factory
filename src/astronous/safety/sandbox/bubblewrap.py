"""Runs a command in new kernel namespaces with bubblewrap: only the granted paths exist and the network is closed."""

import sys
from collections.abc import Iterable
from pathlib import Path

from astronous.safety.sandbox.model import ISOLATION, SANDBOX_HOME, Launch, Plan, Protection, Stop
from astronous.safety.sandbox.plain import with_process_limits
from astronous.safety.sandbox.system import user_ids

RELAY = Path(__file__).with_name("relay.py")
INSIDE = Path("/run/astronous")
PASSWD = "passwd"
BASE = ["--unshare-all", "--unshare-user", "--disable-userns", "--die-with-parent", "--new-session", "--cap-drop", "ALL", "--hostname", "sandbox", "--proc", "/proc", "--dev", "/dev"]  # fmt: skip


class Bubblewrap:
    name = "bubblewrap"
    protections = ISOLATION | {Protection.CRASH}

    def __init__(self, program: str, toolchain: Iterable[Path], memory_is_limited: bool = False) -> None:
        self._program = program
        self._toolchain = tuple(toolchain)
        self._memory_is_limited = memory_is_limited

    def launch(self, plan: Plan) -> Launch:
        uid, gid = user_ids()
        identity = plan.folder / PASSWD
        identity.write_text(f"agent:x:{uid}:{gid}::{SANDBOX_HOME}:/bin/sh\n", encoding="utf-8")
        argv = [self._program, *BASE]
        for folder in ("/dev/shm", "/tmp", str(SANDBOX_HOME)):
            argv += ["--size", str(plan.limits.temporary), "--tmpfs", folder]
        argv += self._toolchain_arguments()
        argv += ["--ro-bind", str(identity), "/etc/passwd"]
        for mount in plan.mounts:
            argv += ["--bind" if mount.writable else "--ro-bind", str(mount.source), str(mount.target)]
        command = plan.command
        if plan.gate:
            argv += [
                "--ro-bind",
                str(RELAY),
                str(INSIDE / "relay.py"),
                "--ro-bind",
                str(plan.gate),
                str(INSIDE / "gate"),
            ]
            argv += ["--ro-bind", sys.base_prefix, sys.base_prefix]
            python = str(Path(sys.executable).resolve())
            command = (python, "-I", "-S", str(INSIDE / "relay.py"), str(INSIDE / "gate"), *command)
        argv += ["--remount-ro", "/dev", "--remount-ro", "/", "--chdir", str(plan.workspace), "--", *command]
        environment = {"HOME": str(SANDBOX_HOME), "TMPDIR": "/tmp", **plan.environment}
        return Launch(
            with_process_limits(tuple(argv), plan.limits, memory=not self._memory_is_limited), environment
        )

    def end(self, plan: Plan) -> Stop | None:
        """Do nothing: the kernel ends a process namespace together with its first process."""
        return None

    def _toolchain_arguments(self) -> list[str]:
        arguments: list[str] = []
        for path in self._toolchain:
            if path.is_symlink() and path.parent == Path("/"):
                arguments += ["--symlink", str(path.readlink()), str(path)]
            else:
                arguments += ["--ro-bind-try", str(path), str(path)]
        return arguments
