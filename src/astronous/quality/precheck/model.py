"""Values a precheck produces. Holds no rule and does no I/O."""

from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Any

from astronous.quality.precheck.text import printable


class State(StrEnum):
    OK = "ok"
    WARNING = "warning"
    REJECTED = "rejected"


class Outcome(StrEnum):
    APPROVED = "approved"
    REJECTED = "rejected"
    ERROR = "error"


@dataclass(frozen=True)
class Item:
    """One problem: where it is and what to do about it."""

    path: str
    detail: str
    line: int | None = None
    subject: str = ""
    inherited: bool = False

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"path": self.path, "detail": self.detail}
        if self.line is not None:
            data["line"] = self.line
        if self.subject:
            data["subject"] = self.subject
        if self.inherited:
            data["inherited"] = True
        return data

    def location(self) -> str:
        return f"{self.path}:{self.line}" if self.line is not None else self.path


@dataclass(frozen=True)
class Check:
    """The result of one rule: `ok` when it found nothing."""

    rule: str
    state: State
    items: tuple[Item, ...] = ()
    required_tests: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule": self.rule,
            "state": self.state.value,
            "items": [item.to_dict() for item in self.items],
        }

    def requiring(self, tests: tuple[str, ...]) -> "Check":
        return replace(self, required_tests=tests)


def rejecting(rule: str, items: list[Item]) -> Check:
    """A check that rejects the change when it has any item."""
    return _check(rule, State.REJECTED, items)


def warning(rule: str, items: list[Item]) -> Check:
    """A check that only reports: its items never reject the change."""
    return _check(rule, State.WARNING, items)


def _check(rule: str, state: State, items: list[Item]) -> Check:
    shown = tuple(
        replace(
            item, path=printable(item.path), detail=printable(item.detail), subject=printable(item.subject)
        )
        for item in items
    )
    return Check(rule, state if items else State.OK, shown)


@dataclass(frozen=True)
class Request:
    """What to check. `tests` is the selection the caller plans to run; `None` means not stated."""

    worktree: str
    base: str | None = None
    tests: tuple[str, ...] | None = None
    full: bool = False
    areas: tuple[str, ...] = ()
    """Files and folders that the request declared; empty means that it declared none."""


@dataclass(frozen=True)
class Verdict:
    outcome: Outcome
    summary: str
    head: str = ""
    base: str | None = None
    clean_tree: bool = True
    changed_files: int = 0
    tests_checked: bool = False
    checks: tuple[Check, ...] = ()
    required_tests: tuple[str, ...] = ()
    stamp: str = ""
    duration_s: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "verdict": self.outcome.value,
            # Changes that are not committed were judged too, so the commit alone did not pass.
            "passed": self.outcome is Outcome.APPROVED and self.clean_tree,
            "commit": self.head,
            "summary": self.summary,
            "base": self.base,
            "clean_tree": self.clean_tree,
            "changed_files": self.changed_files,
            "tests_checked": self.tests_checked,
            "required_tests": list(self.required_tests),
            "stamp": self.stamp,
            "duration_s": self.duration_s,
            "checks": [check.to_dict() for check in self.checks],
        }
