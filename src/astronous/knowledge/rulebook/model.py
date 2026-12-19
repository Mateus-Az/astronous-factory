"""What a rule and a skill are. Values only: nothing here reads a file or decides who receives what."""

import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from astronous.common.errors import AstronousError

DRAFT, ACTIVE, OFF = "draft", "active", "off"
STATES = (DRAFT, ACTIVE, OFF)
DIMENSIONS = ("project", "role", "stage", "path", "provider")
CHECK_KINDS = ("forbid", "require", "forbid_path", "max_size", "command")


@dataclass(frozen=True)
class Problem:
    """Something a person has to fix, and where: `rules/short-names.md:3`."""

    place: str
    message: str

    def __str__(self) -> str:
        return f"{self.place}: {self.message}"


class RulebookError(AstronousError):
    """A rule or a skill was refused. Nothing was changed."""

    def __init__(self, *problems: Problem | str) -> None:
        super().__init__("\n".join(str(problem) for problem in problems))
        self.problems = tuple(problem for problem in problems if isinstance(problem, Problem))


@dataclass(frozen=True)
class Scope:
    """Who a rule is for. An empty field does not narrow it."""

    project: tuple[str, ...] = ()
    role: tuple[str, ...] = ()
    stage: tuple[str, ...] = ()
    path: tuple[str, ...] = ()
    provider: tuple[str, ...] = ()

    def named(self) -> list[tuple[str, tuple[str, ...]]]:
        """Return the fields that narrow the scope, with their values."""
        return [(name, values) for name in DIMENSIONS if (values := getattr(self, name))]

    def __str__(self) -> str:
        return ", ".join(f"{name} {' or '.join(values)}" for name, values in self.named()) or "everywhere"


@dataclass(frozen=True)
class Check:
    """The deterministic half of an enforced rule."""

    kind: str
    """One of `CHECK_KINDS`."""
    value: tuple[str, ...]
    """One pattern; path patterns; an amount and `lines` or `bytes`; or a command and its arguments."""
    timeout: float | None = None

    def __str__(self) -> str:
        return f"{self.kind.replace('_', ' ')} {' '.join(self.value)}"


@dataclass(frozen=True)
class Rule:
    name: str
    text: str
    scope: Scope = field(default_factory=Scope)
    state: str = ACTIVE
    topic: str = ""
    check: Check | None = None
    origin: str = ""
    """The project whose files carry this rule; empty for the person's own."""

    @property
    def key(self) -> str:
        return _key(self.origin, "rules", self.name)

    @property
    def permission(self) -> str:
        """Identify what a person allows: this command, with this limit, in this scope. Empty when nothing runs."""
        if self.check is None or self.check.kind != "command":
            return ""
        return _digest([self.check.value, self.check.timeout, self.scope.named()])


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    scope: Scope = field(default_factory=Scope)
    state: str = ACTIVE
    files: Mapping[str, str] = field(default_factory=dict)
    """Every file beside `SKILL.md`, by its path in the folder, with the digest of its content."""
    scripts: tuple[str, ...] = ()
    """The files that start with `#!`."""
    origin: str = ""

    @property
    def key(self) -> str:
        return _key(self.origin, "skills", self.name)

    @property
    def permission(self) -> str:
        """Identify the exact content of every file a script could be or load. Empty when nothing can be allowed."""
        # A script that a project carries is one of its ordinary files: the factory never starts it.
        return _digest([self.name, sorted(self.files.items())]) if self.scripts and not self.origin else ""


Item = Rule | Skill


@dataclass(frozen=True)
class Book:
    """Everything in use at one moment, and what a person should look at."""

    rules: tuple[Rule, ...] = ()
    skills: tuple[Skill, ...] = ()
    allowed: Mapping[str, str] = field(default_factory=dict)
    """Key of an item to the `permission` a person gave it."""
    problems: tuple[Problem, ...] = ()
    project_has_rules: bool = False
    """A person let the project carry rules of its own, so work that edits them is stopped."""

    @property
    def items(self) -> tuple[Item, ...]:
        return (*self.rules, *self.skills)

    def may_run(self, item: Item) -> bool:
        """Tell whether a person allowed exactly this content."""
        return bool(item.permission) and self.allowed.get(item.key) == item.permission

    def find(self, name: str) -> Item:
        """Return the rule or skill with this name, or with this key (`rules/NAME`, `skills/NAME`).

        Raises:
            RulebookError: Nothing has that name, or a rule and a skill share it.
        """
        found = [item for item in self.items if name in (item.name, item.key)]
        if len(found) == 1:
            return found[0]
        if found:
            raise RulebookError(f"{name} is ambiguous; say {' or '.join(item.key for item in found)}")
        broken = [one for one in self.problems if one.place.split(":")[0].startswith(_places(name))]
        if broken:
            raise RulebookError(*broken)
        raise RulebookError(f"there is no rule or skill {name!r}; see `list`")


def _places(name: str) -> tuple[str, ...]:
    return (f"rules/{name}.md", f"skills/{name}/", f"{name}.md", f"{name}/")


def _key(origin: str, kind: str, name: str) -> str:
    return f"project/{origin}/{kind}/{name}" if origin else f"{kind}/{name}"


def _digest(parts: Iterable[object]) -> str:
    return hashlib.sha256(json.dumps(list(parts)).encode()).hexdigest()
