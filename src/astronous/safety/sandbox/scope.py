"""Adds a systemd user scope to another backend: limits on the sum of all processes, and an end for all of them."""

import subprocess
from collections.abc import Mapping

from astronous.safety.sandbox.errors import SandboxError
from astronous.safety.sandbox.model import CONTROL, Backend, Launch, Plan, Protection, Stop

BUS_VARIABLES = ("DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR")
ANSWER_SECONDS = 20.0
LATE_SECONDS = 60
"""The scope ends by itself this long after the time limit, when the sandbox was killed and could not do it."""


class Scoped:
    def __init__(self, inner: Backend, caller: Mapping[str, str]) -> None:
        self._inner = inner
        self._bus = {name: caller[name] for name in BUS_VARIABLES if name in caller}
        self.name = f"{inner.name}+scope"
        self.protections = inner.protections | CONTROL | {Protection.LIFETIME, Protection.CRASH}

    def launch(self, plan: Plan) -> Launch:
        inner = self._inner.launch(plan)
        limits = plan.limits
        properties = {
            "MemoryMax": limits.memory,
            "MemorySwapMax": 0,
            "TasksMax": limits.processes,
            "CPUQuota": f"{max(1, round(limits.cpu * 100))}%",
            "RuntimeMaxSec": int(limits.time) + LATE_SECONDS,
        }
        argv = [
            "systemd-run",
            "--user",
            "--scope",
            "--quiet",
            "--expand-environment=no",
            f"--unit={_unit(plan)}",
        ]
        argv += [f"--property={name}={value}" for name, value in properties.items()]
        argv += ["--", "env", "-u", "INVOCATION_ID"]
        for name in self._bus:
            if name not in inner.environment:
                argv += ["-u", name]
        return Launch((*argv, *inner.argv), {**self._bus, **inner.environment})

    def end(self, plan: Plan) -> Stop | None:
        stopped = self._inner.end(plan)
        unit = _unit(plan)
        self._control("kill", "--signal=SIGKILL", unit)
        self._control("stop", unit)
        result = self._control("show", "--property=Result", "--value", unit)
        self._control("reset-failed", unit)
        return Stop.MEMORY if result == "oom-kill" else stopped

    def _control(self, *arguments: str) -> str:
        """Ask systemd. A scope that already ended is the normal case, so a refusal is not an error."""
        try:
            answer = subprocess.run(
                ["systemctl", "--user", *arguments],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                timeout=ANSWER_SECONDS,
                encoding="utf-8",
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise SandboxError(f"cannot confirm that {arguments[-1]} ended: {error}") from error
        return answer.stdout.strip()


def _unit(plan: Plan) -> str:
    return f"astronous-sandbox-{plan.run_id}.scope"
