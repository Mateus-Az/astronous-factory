"""Checks the installation: Python, Git, WSL, agent programs, logins, disk, clock, ports and folders. Prints one fix per problem.

It never reads a credential: a login is "the account's folder exists and is not empty", nothing more.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from astronous.adapters import allows
from astronous.common.commands import shown
from astronous.common.errors import ConfigError
from astronous.common.files import read_yaml
from astronous.common.paths import own_command
from astronous.interface.onboarding.host import Host
from astronous.interface.onboarding.platform import has_path_separator
from astronous.knowledge.rulebook import agent_command

Status = Literal["ok", "warn", "fail"]
MIN_PYTHON = (3, 11)
MIN_GIT = (2, 25)
DEFAULT_PORT = 7410
WARN_FREE_GB = 10
FAIL_FREE_GB = 1
MAX_SKEW_SECONDS = 5.0
SECRET_MODE_MASK = 0o077
GIB = 1024**3
KERNEL_RELEASE_FILE = Path("/proc/sys/kernel/osrelease")
WINDOWS_MOUNT = Path("/mnt")


@dataclass(frozen=True)
class Check:
    name: str
    status: Status
    detail: str
    fix: str = ""


@dataclass(frozen=True)
class Setup:
    """The parts of `astronous.yaml` that doctor needs, read loosely so a half-written file does not stop it."""

    programs: tuple[str, ...] = ()
    account_homes: tuple[tuple[str, Path], ...] = ()
    port: int = DEFAULT_PORT
    present: bool = False
    allow_lists: tuple[tuple[str, tuple[str, ...]], ...] = ()


@dataclass(frozen=True)
class Here:
    """The folder doctor runs in (a project, usually) and the kernel release: what tells a WSL from a Linux of its own."""

    folder: Path
    kernel_release: str

    @classmethod
    def now(cls) -> "Here":
        return cls(folder=Path.cwd(), kernel_release=_kernel_release())


def _kernel_release() -> str:
    try:
        return KERNEL_RELEASE_FILE.read_text(encoding="utf-8").strip()
    except OSError:  # no /proc: Windows of its own, or another system
        return ""


def read_setup(config: Path) -> Setup:
    try:
        raw = read_yaml(config, None)
    except (
        ConfigError,
        OSError,
        UnicodeDecodeError,
    ):  # `validate` reports a broken file; doctor goes on without it
        return Setup()
    if not isinstance(raw, dict):
        return Setup()
    return Setup(
        programs=_programs(raw.get("adapters")),
        account_homes=_homes(raw.get("accounts")),
        port=_listen_port(raw.get("factory")),
        present=True,
        allow_lists=_allow_lists(raw.get("adapters")),
    )


def _programs(adapters: Any) -> tuple[str, ...]:
    if not isinstance(adapters, dict):
        return ()
    found = {
        str(spec["start"][0])
        for spec in adapters.values()
        if isinstance(spec, dict) and isinstance(spec.get("start"), list) and spec["start"]
    }
    return tuple(sorted(found))


def _allow_lists(adapters: Any) -> tuple[tuple[str, tuple[str, ...]], ...]:
    if not isinstance(adapters, dict):
        return ()
    found = [
        (str(name), tuple(str(entry).strip() for entry in spec["allowed_commands"]))
        for name, spec in adapters.items()
        if isinstance(spec, dict) and isinstance(spec.get("allowed_commands"), list)
    ]
    return tuple(sorted(found))


def _homes(accounts: Any) -> tuple[tuple[str, Path], ...]:
    if not isinstance(accounts, dict):
        return ()
    homes = [
        (str(name), Path(str(spec["home"])).expanduser())
        for name, spec in accounts.items()
        if isinstance(spec, dict) and spec.get("home") and spec.get("enabled", False) is True
    ]
    return tuple(sorted(homes))


def _listen_port(factory: Any) -> int:
    listen = factory.get("listen") if isinstance(factory, dict) else None
    try:
        return int(str(listen).rsplit(":", 1)[1])
    except (IndexError, ValueError):
        return DEFAULT_PORT


def run_doctor(
    host: Host, home: Path, config: Path, known_programs: tuple[str, ...], here: Here | None = None
) -> tuple[Check, ...]:
    """Run every check. The same machine gives the same list, in the same order."""
    setup = read_setup(config)
    here = Here.now() if here is None else here
    checks = [
        _python(host),
        _git(host),
        *_wsl(here, home),
        *_agent_programs(host, setup, known_programs),
        *_logins(host, setup),
        *(_read_commands(name, entries, home) for name, entries in setup.allow_lists),
        _disk(host, home),
        _clock(host, home),
        _port(host, setup),
        *_folders(host, home, config, setup),
    ]
    return tuple(checks)


def _python(host: Host) -> Check:
    version = host.python_version()
    text = ".".join(map(str, version))
    if version[:2] >= MIN_PYTHON:
        return Check("python", "ok", f"Python {text}")
    return Check(
        "python",
        "fail",
        f"Python {text} is older than 3.11",
        "install Python 3.11 or newer and run astronous with it",
    )


def _git(host: Host) -> Check:
    if host.which("git") is None:
        return Check("git", "fail", "git is not on PATH", host.platform().git_install_fix)
    output = host.version_output(("git", "--version")) or ""
    version = _parse_version(output)
    if version is not None and version < MIN_GIT:
        return Check(
            "git", "fail", f"{output} is older than 2.25", "update Git; worktrees need 2.25 or newer"
        )
    return Check("git", "ok", output or "git found")


def _parse_version(text: str) -> tuple[int, int] | None:
    for word in text.split():
        parts = word.split(".")
        if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
            return int(parts[0]), int(parts[1])
    return None


def _wsl_version(release: str) -> int | None:
    """1 or 2 when the kernel comes from WSL; None on a Linux of its own."""
    lowered = release.lower()
    if "microsoft" not in lowered:
        return None
    return 2 if "standard" in lowered else 1


def _wsl(here: Here, home: Path) -> list[Check]:
    version = _wsl_version(here.kernel_release)
    if version is None:
        return []
    checks = [_wsl_kernel(version, here.kernel_release)]
    slow = [path for path in (home, here.folder) if _on_windows_disk(path)]
    if slow:
        checks.append(
            Check(
                "wsl-path",
                "warn",
                "on the Windows disk (/mnt/): "
                + ", ".join(str(path) for path in slow)
                + "; every read crosses into Windows and file modes are not kept",
                "keep the home and the projects inside the Linux home, for example ~/src/NAME",
            )
        )
    return checks


def _wsl_kernel(version: int, release: str) -> Check:
    if version == 2:
        return Check("wsl", "ok", f"WSL 2, kernel {release}")
    return Check(
        "wsl",
        "warn",
        f"WSL 1, kernel {release}; it has no pidfd_open, so an agent program cannot be followed",
        "convert it to WSL 2: wsl --set-version <distribution> 2, after a backup",
    )


def _on_windows_disk(path: Path) -> bool:
    resolved = path.expanduser().resolve()
    mount = WINDOWS_MOUNT.resolve()
    return resolved == mount or mount in resolved.parents


def _agent_programs(host: Host, setup: Setup, known: tuple[str, ...]) -> list[Check]:
    if setup.programs:
        return [_program(host, name) for name in setup.programs]
    found = [name for name in known if host.which(name) is not None]
    if found:
        return [Check("agent-programs", "ok", "found on PATH: " + ", ".join(found))]
    return [
        Check(
            "agent-programs",
            "warn",
            "no known agent program on PATH",
            "install the agent program you use, then describe it under adapters",
        )
    ]


def _program(host: Host, name: str) -> Check:
    if host.which(name) is not None or (has_path_separator(name) and host.mode(Path(name)) is not None):
        return Check(f"agent:{name}", "ok", f"{name} found")
    return Check(
        f"agent:{name}",
        "fail",
        f"{name} is named in adapters but is not on PATH",
        f"install {name} or fix adapters.*.start in astronous.yaml",
    )


def _logins(host: Host, setup: Setup) -> list[Check]:
    return [_login(host, name, path) for name, path in setup.account_homes]


def _login(host: Host, name: str, path: Path) -> Check:
    has = host.has_entries(path)
    label = f"login:{name}"
    if has:
        return Check(label, "ok", f"{path} has a login")
    reason = "does not exist" if has is None else "is empty"
    return Check(
        label,
        "fail",
        f"{path} {reason}, so account {name} is not logged in",
        f"log in with the agent program using home {path}, or set enabled: false",
    )


def _read_commands(adapter: str, entries: tuple[str, ...], home: Path) -> Check:
    needed = (
        shown((*agent_command(home), "read")),
        shown((*own_command("knowledge.messaging"), "--root")),
    )
    missing = [command for command in needed if not allows(entries, command)]
    label = f"commands:{adapter}"
    if not missing:
        return Check(label, "ok", "its agents may read skills and messages")
    return Check(
        label,
        "warn",
        "allowed_commands blocks the read commands, so skills and messages reach its agents as plain files, "
        "without skill scripts or read receipts",
        f"allow in the agent program and add to adapters.{adapter}.allowed_commands: "
        + " AND ".join(f"`{command}`" for command in missing),
    )


def _disk(host: Host, home: Path) -> Check:
    free = host.free_bytes(home)
    if free is None:
        return Check(
            "disk",
            "warn",
            "free disk space could not be read",
            f"check the free space of {home} with {host.platform().disk_check_tool}",
        )
    gigabytes = free // GIB
    if gigabytes < FAIL_FREE_GB:
        return Check(
            "disk", "fail", f"{gigabytes} GB free", f"free at least {WARN_FREE_GB} GB where {home} lives"
        )
    if gigabytes < WARN_FREE_GB:
        return Check(
            "disk", "warn", f"{gigabytes} GB free", f"free space so that at least {WARN_FREE_GB} GB remain"
        )
    return Check("disk", "ok", f"{gigabytes} GB free")


def _clock(host: Host, home: Path) -> Check:
    skew = host.clock_skew_seconds(home)
    if skew is None:
        return Check(
            "clock",
            "warn",
            "the clock could not be compared with the file system",
            f"check the date with `{host.platform().date_check_command}` and the folder permissions",
        )
    if skew > MAX_SKEW_SECONDS:
        return Check(
            "clock",
            "fail",
            f"the clock differs from the file system by {skew:.0f} s",
            host.platform().clock_sync_fix,
        )
    return Check("clock", "ok", "clock agrees with the file system")


def _port(host: Host, setup: Setup) -> Check:
    if host.port_is_free(setup.port):
        return Check("port", "ok", f"127.0.0.1:{setup.port} is free")
    return Check(
        "port",
        "warn",
        f"127.0.0.1:{setup.port} is in use",
        host.platform().port_fix(setup.port),
    )


def _folders(host: Host, home: Path, config: Path, setup: Setup) -> list[Check]:
    if not home.is_dir():
        return [Check("home", "fail", f"{home} does not exist", "run: astronous init")]
    checks = [_home_writable(host, home), _config_present(config, setup)]
    checks.extend(_secrets(host, home))
    return checks


def _home_writable(host: Host, home: Path) -> Check:
    if host.is_writable_folder(home):
        return Check("home", "ok", f"{home} is writable")
    return Check("home", "fail", f"{home} is not writable by you", host.platform().home_writable_fix(home))


def _config_present(config: Path, setup: Setup) -> Check:
    if setup.present:
        return Check("config", "ok", f"{config} found")
    return Check(
        "config", "warn", f"{config} is missing or unreadable", "run: astronous init, or: astronous add PATH"
    )


def _secrets(host: Host, home: Path) -> list[Check]:
    secrets = [home / "secrets" / name for name in ("worker", "operator")]
    return [_secret(host, path) for path in secrets if host.mode(path) is not None]


def _secret(host: Host, path: Path) -> Check:
    name = f"secret:{path.name}"
    try:
        remedy = host.remedy_if_exposed(path)
    except OSError as error:
        return Check(name, "warn", f"nobody could say who reads {path}: {error}", "look at its permissions")
    if remedy:
        mode = "" if host.platform().is_windows else f" (mode {host.mode(path):o})"
        return Check(name, "fail", f"{path} can be read by others{mode}", f"run: {remedy}")
    return Check(name, "ok", f"{path} is private")


def summary(checks: tuple[Check, ...]) -> Mapping[str, int]:
    return {status: sum(1 for check in checks if check.status == status) for status in ("ok", "warn", "fail")}
