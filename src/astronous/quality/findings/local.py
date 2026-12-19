"""Settles reviews on this machine: disposable copies of the commit and its base, the guard, and one ledger."""

import os
import shlex
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from astronous.common.clock import system_clock
from astronous.common.paths import home
from astronous.quality.findings.advice import CommandAdviser
from astronous.quality.findings.history import Round
from astronous.quality.findings.ledger import Ledger
from astronous.quality.findings.model import Review
from astronous.quality.findings.process import Limits
from astronous.quality.findings.repository import export, read_change
from astronous.quality.findings.service import settle_round
from astronous.quality.findings.settings import Settings
from astronous.quality.findings.settle import Case, Tools
from astronous.quality.findings.tree import CommandPolicy, FolderTree
from astronous.quality.programs import visible_variables
from astronous.quality.roles import RolesConfig
from astronous.safety.guard import Guard

CheckOut = Callable[[Path, str, Path], None]


@dataclass(frozen=True)
class Reviewed:
    """What was judged, and what its reviewers answered about it."""

    request: str
    repository: Path
    base: str
    commit: str
    risk: str
    requirement: str
    reviews: tuple[Review, ...]


@dataclass(frozen=True)
class Settler:
    settings: Settings
    roles: RolesConfig
    environ: Mapping[str, str] = field(default_factory=lambda: dict(os.environ))

    def settle(self, reviewed: Reviewed, wrap: tuple[str, ...] = (), check_out: CheckOut = export) -> Round:
        """Check the proof of every finding and decide.

        Args:
            reviewed: The commit and its reviews.
            wrap: Put before each command of a reviewer.
            check_out: Puts the files of a commit in a folder; another one than `export` can share their content.
        """
        change = read_change(reviewed.repository, reviewed.base, reviewed.commit)
        case = Case(reviewed.request, reviewed.risk, reviewed.requirement, change, reviewed.reviews)
        with tempfile.TemporaryDirectory(prefix="astronous-findings-", ignore_cleanup_errors=True) as scratch:
            trees = {name: Path(scratch) / name for name in ("change", "base")}
            check_out(reviewed.repository, change.commit, trees["change"])
            check_out(reviewed.repository, change.base, trees["base"])
            tools = Tools(
                self._tree(trees["change"], wrap),
                self._tree(trees["base"], wrap),
                self.roles,
                self.adviser(reviewed.repository),
                time.monotonic,
            )
            return settle_round(case, self.ledger(), self.settings, tools)

    def ledger(self) -> Ledger:
        return Ledger(home(self.environ) / "findings" / "findings.db", system_clock, self.settings.keep_days)

    def adviser(self, folder: Path) -> CommandAdviser | None:
        settings = self.settings
        if not settings.advisers:
            return None
        return CommandAdviser(settings.advisers, folder, self.environ, settings.adviser_timeout_s)

    def _tree(self, folder: Path, wrap: tuple[str, ...]) -> FolderTree:
        settings = self.settings
        visible = visible_variables(settings.environment, self.environ)
        limits = Limits(settings.run_timeout_s, settings.output_tail_bytes)
        return FolderTree(folder, visible, limits, settings.max_file_bytes, guard_policy(self.environ), wrap)


def guard_policy(environ: Mapping[str, str]) -> CommandPolicy:
    """Judge a reviewer's command with the guard rules.

    The factory runs it, in a disposable copy, so the rules of a builder apply and not those of a read-only reviewer.
    Unlike for a running agent, a guard that fails here refuses.
    """
    guard = Guard(environ)

    def refuse(argv: Sequence[str], folder: Path) -> str:
        event = {
            "action": "command",
            "command": shlex.join(argv),
            "current_dir": str(folder),
            "role": "builder",
        }
        decision = guard.judge(event)
        if decision.internal_error:
            return f"the guard could not judge it: {decision.internal_error}"
        violation = decision.violation
        return f"guard rule {violation.rule}" if violation and not decision.allowed else ""

    return refuse
