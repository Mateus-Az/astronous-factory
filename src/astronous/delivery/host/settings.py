"""Reads `config/host.yaml`: which projects use which host, and what each may send. Never reads a secret's value."""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from astronous.common.errors import ConfigError
from astronous.common.files import read_yaml
from astronous.config.units import parse_duration

GITHUB, GIT = "github", "git"
LOOPBACK = ("127.0.0.1", "localhost", "::1")
_PROJECT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}")
_BRANCH = re.compile(r"(?!.*(\.\.|//|@\{|\.lock(/|$)))[A-Za-z0-9][A-Za-z0-9._/-]*[A-Za-z0-9_-]")
_DEFAULTS: Mapping[str, Any] = {
    "host": None,
    "repository": "",
    "remote": "",
    "clone": None,
    "base": "main",
    "send": False,
    "draft": True,
    "label": "astronous",
    "branch_prefix": "astronous-pr/",
    "requesters": [],
    "people": {},
    "token": {},
    "login": "",
    "api": "https://api.github.com",
    "poll": "60s",
    "writes_per_cycle": 40,
    "webhook": {},
}


@dataclass(frozen=True)
class SecretSource:
    """Where a secret is, never the secret."""

    file: Path | None = None
    environment: str = ""


@dataclass(frozen=True)
class Webhook:
    address: str
    port: int
    secret: SecretSource


@dataclass(frozen=True)
class Settings:
    project: str
    host: str
    clone: Path
    remote: str
    repository: str = ""
    base: str = "main"
    send: bool = False
    draft: bool = True
    label: str = "astronous"
    branch_prefix: str = "astronous-pr/"
    requesters: frozenset[str] = frozenset()
    """Lowercase logins whose issues are taken; empty means whoever can set the label decides."""
    people: Mapping[str, str] = field(default_factory=dict)
    """Lowercase host login to the factory's name of that person."""
    token: SecretSource | None = None
    login: str = ""
    api: str = "https://api.github.com"
    poll: float = 60.0
    writes_per_cycle: int = 40
    webhook: Webhook | None = None

    def branch(self, request: str) -> str:
        return self.branch_prefix + request


def load_projects(path: Path) -> dict[str, Settings]:
    """Return the settings of every project of the file; none when there is no file.

    Raises:
        ConfigError: The file or a value is wrong.
    """
    return {name: load_settings(path, name) for name in _read_projects(path)} if path.exists() else {}


def load_settings(path: Path, project: str) -> Settings:
    """Return the settings of one project.

    Raises:
        ConfigError: The file or the project is missing, or a value is wrong. Every problem is listed.
    """
    projects = _read_projects(path)
    if project not in projects:
        raise ConfigError(f"{path}: no project {project!r}; known: {', '.join(map(str, sorted(projects)))}")
    return parse_settings(project, projects[project], path.parent)


def _read_projects(path: Path) -> dict[str, Any]:
    document = read_yaml(path)
    projects = document.get("projects") if isinstance(document, dict) else None
    if not isinstance(projects, dict):
        raise ConfigError(f"{path}: needs `projects`, with one entry per project")
    if set(document) != {"projects"}:
        raise ConfigError(f"{path}: the only key at the top is `projects`")
    return projects


def parse_settings(project: str, raw: object, folder: Path) -> Settings:
    """Check one project's entry. Relative paths start at `folder`."""
    if not isinstance(raw, dict):
        raise ConfigError(f"projects.{project}: must be a mapping")
    reader = _Reader(project, {**_DEFAULTS, **raw}, folder)
    reader.refuse_unknown(raw)
    settings = reader.read()
    if reader.problems:
        raise ConfigError("\n".join(reader.problems))
    return settings


class _Reader:
    def __init__(self, project: str, values: Mapping[str, Any], folder: Path) -> None:
        self.problems: list[str] = []
        self._project = project
        self._values = values
        self._folder = folder

    def refuse_unknown(self, raw: Mapping[str, Any]) -> None:
        for key in sorted(set(map(str, raw)) - set(_DEFAULTS)):
            self._refuse(key, f"unknown key; known: {', '.join(_DEFAULTS)}")

    def read(self) -> Settings:
        if not _PROJECT.fullmatch(self._project):
            self._refuse("name", "use up to 40 letters, digits, _ and -")
        host = self._values["host"]
        if host not in (GITHUB, GIT):
            self._refuse("host", f"must be {GITHUB} or {GIT}, not {host!r}")
        writes = self._values["writes_per_cycle"]
        if isinstance(writes, bool) or not isinstance(writes, int) or writes < 1:
            self._refuse("writes_per_cycle", "must be a whole number above 0")
        repository = self._text("repository")
        return Settings(
            project=self._project,
            host=str(host),
            clone=self._folder / Path(self._required("clone")).expanduser(),
            remote=self._remote(str(host), repository),
            repository=repository,
            base=self._base(),
            send=self._flag("send"),
            draft=self._flag("draft"),
            label=self._label(),
            branch_prefix=self._prefix(),
            requesters=self._requesters(),
            people=self._people(),
            token=self._secret("token", self._values["token"]) if host == GITHUB else None,
            login=self._text("login"),
            api=self._api(),
            poll=self._poll(),
            writes_per_cycle=writes,
            webhook=self._webhook(),
        )

    def _refuse(self, key: str, defect: str) -> None:
        self.problems.append(f"projects.{self._project}.{key}: {defect}")

    def _text(self, key: str) -> str:
        value = self._values[key]
        if isinstance(value, str) and "\n" not in value and "\0" not in value:
            return value
        self._refuse(key, "is required" if value is None else "must be a text of one line")
        return ""

    def _required(self, key: str) -> str:
        value = self._text(key)
        if not value and self._values[key] == "":
            self._refuse(key, "is required")
        return value

    def _flag(self, key: str) -> bool:
        value = self._values[key]
        if not isinstance(value, bool):
            self._refuse(key, "must be true or false")
        return value is True

    def _label(self) -> str:
        label = self._text("label")
        if not label or "," in label:
            self._refuse("label", "must be one label, without a comma")
        return label

    def _base(self) -> str:
        base = self._text("base")
        if not _BRANCH.fullmatch(base):
            self._refuse("base", f"{base!r} is not the name of a branch")
        return base

    def _prefix(self) -> str:
        prefix = self._text("branch_prefix")
        if not prefix.endswith("/") or not _BRANCH.fullmatch(f"{prefix}x"):
            self._refuse("branch_prefix", f"{prefix!r} must start a branch name and end with /")
        return prefix

    def _remote(self, host: str, repository: str) -> str:
        remote = self._text("remote")
        if host == GITHUB and not re.fullmatch(r"[A-Za-z0-9-]+/(?!\.\.?$)[A-Za-z0-9._-]+", repository):
            self._refuse("repository", "must be owner/name, such as example/web-shop")
        if host == GIT and not remote:
            self._refuse("remote", "is required: the address Git pushes to")
        if remote.startswith("-") or "::" in remote:
            self._refuse("remote", "must be a path or an address, not an option or a remote helper")
        parts = urlsplit(remote)
        if parts.scheme in ("http", "https") and parts.username is not None:
            self._refuse("remote", "must not contain a user or a token; use `token`")
        return remote or f"https://github.com/{repository}.git"

    def _requesters(self) -> frozenset[str]:
        value = self._values["requesters"]
        if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
            self._refuse("requesters", "must be a list of logins")
            return frozenset()
        return frozenset(item.lower() for item in value)

    def _people(self) -> dict[str, str]:
        value = self._values["people"]
        if not isinstance(value, dict) or not all(
            isinstance(text, str) and text for pair in value.items() for text in pair
        ):
            self._refuse("people", "must map a login to a person, such as {some-login: owner}")
            return {}
        return {login.lower(): person for login, person in value.items()}

    def _secret(self, key: str, value: object) -> SecretSource:
        if isinstance(value, dict) and len(value) == 1:
            kind, where = next(iter(value.items()))
            if isinstance(where, str) and where and kind == "file":
                return SecretSource(file=self._folder / Path(where).expanduser())
            if isinstance(where, str) and where and kind == "environment":
                return SecretSource(environment=where)
        self._refuse(key, "must be {file: PATH} or {environment: NAME}; never write the secret itself here")
        return SecretSource()

    def _api(self) -> str:
        api = self._text("api").rstrip("/")
        parts = urlsplit(api)
        if parts.scheme != "https" and not (parts.scheme == "http" and parts.hostname in LOOPBACK):
            self._refuse("api", "must start with https://, or the token would travel in the clear")
        return api

    def _poll(self) -> float:
        try:
            seconds = parse_duration(self._values["poll"])
        except ConfigError as error:
            self._refuse("poll", str(error))
            return 60.0
        if seconds < 1:
            self._refuse("poll", "must be at least 1s")
        return seconds

    def _webhook(self) -> Webhook | None:
        value = self._values["webhook"]
        if value == {}:
            return None
        if not isinstance(value, dict) or set(value) != {"listen", "secret"}:
            self._refuse("webhook", "needs `listen` and `secret`")
            return None
        match = re.fullmatch(r"([0-9A-Za-z.-]+):(\d{1,5})", str(value["listen"]))
        if not match or int(match[2]) > 65_535 or match[1] not in LOOPBACK:
            self._refuse("webhook.listen", "must be 127.0.0.1:PORT; put a tunnel or a proxy in front of it")
            return None
        return Webhook(match[1], int(match[2]), self._secret("webhook.secret", value["secret"]))
