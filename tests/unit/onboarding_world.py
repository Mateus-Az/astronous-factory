"""Made-up projects, a made-up machine and a scripted runner for the onboarding tests."""

import io
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from astronous.common.errors import ConfigError
from astronous.config import load
from astronous.interface.onboarding.platform import POSIX, Platform
from astronous.interface.onboarding.runner import RunResult
from astronous.interface.onboarding.terminal import Terminal

GIB = 1024**3

PYTHON = {
    "pyproject.toml": "[tool.pytest]\n[tool.ruff]\n",
    "src/app/main.py": "x = 1\n",
    "tests/test_main.py": "pass\n",
}
NODE = {
    "package.json": json.dumps({"scripts": {"build": "tsc", "lint": "eslint .", "test": "jest"}}),
    "package-lock.json": "{}",
    "src/index.ts": "export {}\n",
}
JAVA_GRADLE = {
    "build.gradle": "plugins {}\n",
    "gradlew": "#!/bin/sh\n",
    "src/main/java/App.java": "class App {}\n",
}
JAVA_MAVEN = {
    "pom.xml": "<project/>\n",
    "mvnw": "#!/bin/sh\n",
    "src/main/java/App.java": "class App {}\n",
}
GO = {"go.mod": "module example\n", "main.go": "package main\n"}
RUST = {"Cargo.toml": '[package]\nname = "x"\n', "src/main.rs": "fn main() {}\n"}
CPP = {"CMakeLists.txt": "enable_testing()\nadd_test(a a)\n", "src/a.cpp": "int main() {}\n"}
DOTNET = {"App.sln": "", "App/App.csproj": "<Project/>", "App/Program.cs": "class P {}\n"}
GAME = {"Game.uproject": "{}", "Source/Game.cpp": "int x;\n", "Content/a.uasset": ""}
MAKE_ONLY = {"Makefile": "test:\n\techo ok\n\nlint:\n\techo ok\n", "notes.txt": "hello\n"}
MONOREPO = {
    "package.json": json.dumps({"workspaces": ["packages/*"], "scripts": {"test": "turbo test"}}),
    "pnpm-lock.yaml": "",
    "packages/ui/package.json": json.dumps({"scripts": {"test": "vitest"}}),
    "packages/api/package.json": json.dumps({"scripts": {"test": "vitest"}}),
    "services/billing/go.mod": "module billing\n",
    "services/billing/main.go": "package main\n",
    "tools/report/pyproject.toml": "[tool.pytest]\n",
}
RISKY = {
    "db/migrate/001_users.sql": "create table users();\n",
    ".env": "A=1\n",
    "Dockerfile": "FROM scratch\n",
    ".github/workflows/ci.yml": "on: push\n",
    "AGENTS.md": "# rules\n",
}


def make_project(root: Path, *layers: Mapping[str, str]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for layer in layers:
        for name, text in layer.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
    return root


def lenient_validator(path: Path) -> None:
    """The real validator, except for problems in sections that onboarding does not write (the flow comes from another module)."""
    try:
        load(path)
    except ConfigError as error:
        mine = [
            line
            for line in str(error).splitlines()
            if re.search(r"\b(projects|gates|machines|accounts|providers|adapters)\.", line)
        ]
        if mine:
            raise ConfigError("\n".join(mine)) from error


@dataclass
class FakeHost:
    python: tuple[int, int, int] = (3, 12, 1)
    programs: dict[str, str] = field(
        default_factory=lambda: {"git": "/usr/bin/git", "claude": "/usr/bin/claude"}
    )
    git_version: str = "git version 2.43.0"
    free: int | None = 50 * GIB
    cpus: int = 8
    memory: int | None = 16 * GIB
    free_ports: bool = True
    skew: float | None = 0.1
    modes: dict[Path, int] = field(default_factory=dict)
    exposed: tuple[Path, ...] = ()
    """Secrets whose access list on Windows lets others in, whatever their mode says."""
    entries: dict[Path, bool | None] = field(default_factory=dict)
    writable: bool = True
    asked: list[Path] = field(default_factory=list)
    os_platform: Platform = POSIX

    def platform(self) -> Platform:
        return self.os_platform

    def python_version(self) -> tuple[int, int, int]:
        return self.python

    def which(self, program: str) -> str | None:
        return self.programs.get(program)

    def version_output(self, argv: tuple[str, ...]) -> str | None:
        return self.git_version

    def free_bytes(self, path: Path) -> int | None:
        return self.free

    def cpu_count(self) -> int:
        return self.cpus

    def memory_bytes(self) -> int | None:
        return self.memory

    def port_is_free(self, port: int) -> bool:
        return self.free_ports

    def clock_skew_seconds(self, directory: Path) -> float | None:
        return self.skew

    def mode(self, path: Path) -> int | None:
        return self.modes.get(path)

    def remedy_if_exposed(self, path: Path) -> str:
        if path in self.exposed:
            return f'icacls "{path}"'
        is_open = not self.os_platform.is_windows and self.modes[path] & 0o077
        return f"chmod 600 {path}" if is_open else ""

    def is_writable_folder(self, path: Path) -> bool:
        return self.writable

    def has_entries(self, path: Path) -> bool | None:
        self.asked.append(path)
        return self.entries.get(path)


class ScriptedRunner:
    """Answers by the first word of the command; records every call."""

    def __init__(self, results: Mapping[str, RunResult] | None = None) -> None:
        self.results = dict(results or {})
        self.calls: list[tuple[str, ...]] = []
        self.cwds: list[Path] = []

    def run(self, argv: tuple[str, ...], cwd: Path, timeout: float, env: Mapping[str, str]) -> RunResult:
        self.calls.append(argv)
        self.cwds.append(cwd)
        return self.results.get(argv[0], RunResult("passed", 0, 0.01, ""))


def terminal(answers: str = "", interactive: bool = False) -> tuple[Terminal, io.StringIO, io.StringIO]:
    out, err = io.StringIO(), io.StringIO()
    stdin = _Stdin(answers, interactive)
    return Terminal(out=out, err=err, stdin=stdin), out, err  # type: ignore[arg-type]


class _Stdin(io.StringIO):
    def __init__(self, text: str, tty: bool) -> None:
        super().__init__(text)
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty
