"""Runs the enforced rules on a change. Each rule passes, blocks, or gives no answer; none can approve anything.

A rule that could not be judged (a slow pattern, a command that was not allowed or did not end) is never counted as
passed, and never blamed on the work.
"""

import json
import os
import sys
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from astronous.common.paths import same_place
from astronous.knowledge.rulebook.change import Change, Content, Line, numbered
from astronous.knowledge.rulebook.globs import matches
from astronous.knowledge.rulebook.model import Book, Check, Rule
from astronous.knowledge.rulebook.process import Finished, run_limited
from astronous.knowledge.rulebook.select import Request, could_hold, governing

PROJECT_FOLDER = ".astronous"
"""Where a project carries its own rules and skills."""
_MATCHER = Path(__file__).with_name("matcher.py")
_START_S = 10.0
_OUTPUT_CHARS = 1500


@dataclass(frozen=True)
class Finding:
    """One place that breaks a rule."""

    rule: str
    path: str
    line: int | None
    problem: str
    text: str
    """The text of the rule: what to do instead."""


@dataclass(frozen=True)
class Report:
    checked: tuple[str, ...]
    """The rules that had something to judge in this change."""
    findings: tuple[Finding, ...]
    unanswered: Mapping[str, str]
    """Rule to the reason it gave no answer."""

    @property
    def outcome(self) -> str:
        if self.findings:
            return "blocked"
        return "no answer" if self.unanswered else "passed"


@dataclass(frozen=True)
class Runner:
    """What the checks need from outside."""

    command_seconds: float
    pattern_seconds: float
    refuse_command: Callable[[tuple[str, ...], str], str]
    """Say why the safety checks forbid a command in a folder; an empty text lets it run."""
    mask: Callable[[str], str]
    """Hide the secrets in what a command printed."""


@dataclass
class _Work:
    change: Change
    files: dict[Rule, list[str]]
    findings: list[Finding] = field(default_factory=list)
    unanswered: dict[str, str] = field(default_factory=dict)

    def block(self, rule: Rule, path: str, line: int | None, problem: str) -> None:
        self.findings.append(Finding(rule.name, path, line, problem, rule.text))


def check_change(book: Book, request: Request, change: Change, runner: Runner) -> Report:
    """Judge a change by every enforced rule that holds for one of its files."""
    files: dict[Rule, list[str]] = defaultdict(list)
    candidates = [rule for rule in book.rules if (rule.check or rule.topic) and could_hold(rule, request)]
    for path in change.paths:
        for rule in governing(candidates, request, path):
            if rule.check:
                files[rule].append(path)
    work = _Work(change, files)
    _guard_project_rules(work, book)
    return _run(work, book, runner)


def try_rule(rule: Rule, book: Book, change: Change, runner: Runner) -> Report:
    """Judge a change by one rule alone, whatever its state, to see what it would block."""
    paths = [
        path for path in change.paths if not rule.scope.path or any(matches(p, path) for p in rule.scope.path)
    ]
    return _run(_Work(change, {rule: paths} if paths else {}), book, runner)


def _guard_project_rules(work: _Work, book: Book) -> None:
    """Stop work that edits the rules it is judged by."""
    for path in work.change.paths if book.project_has_rules else ():
        if same_place(path.split("/")[0]) == PROJECT_FOLDER:
            text = "A person changes the rules of a project."
            work.findings.append(
                Finding("project-rules", path, None, "changes the rules of the project", text)
            )


def _run(work: _Work, book: Book, runner: Runner) -> Report:
    patterns: dict[str, tuple[Rule, Check]] = {}
    for rule, paths in work.files.items():
        check = rule.check
        if check is None:
            continue
        if check.kind in ("forbid", "require"):
            patterns[rule.key] = (rule, check)
        elif check.kind == "forbid_path":
            _forbid_paths(work, rule, check, paths)
        elif check.kind == "max_size":
            _limit_sizes(work, rule, check, paths)
        else:
            _run_command(work, rule, check, book, runner)
    if patterns:
        _match_patterns(work, patterns, runner.pattern_seconds)
    findings = sorted(work.findings, key=lambda one: (one.rule, one.path, one.line or 0))
    return Report(tuple(sorted(rule.name for rule in work.files)), tuple(findings), work.unanswered)


def _forbid_paths(work: _Work, rule: Rule, check: Check, paths: list[str]) -> None:
    for path in paths:
        if any(matches(pattern, path) for pattern in check.value):
            work.block(rule, path, None, "must not change")


def _limit_sizes(work: _Work, rule: Rule, check: Check, paths: list[str]) -> None:
    limit, unit = int(check.value[0]), check.value[1]
    for path in paths:
        if path in work.change.deleted:
            continue
        content = work.change.read(path)
        if content is None:
            continue
        if content.is_unreadable or (unit == "lines" and content.text is None):
            _report_unread(work, rule, path, content)
            continue
        size = content.size if unit == "bytes" else len(numbered(content.text or ""))
        if size > limit:
            work.block(rule, path, None, f"has {size} {unit}; the limit is {limit}")


def _run_command(work: _Work, rule: Rule, check: Check, book: Book, runner: Runner) -> None:
    folder = work.change.folder
    if not book.may_run(rule):
        work.unanswered[rule.name] = f"nobody allowed its command yet; read it and run `allow {rule.name}`"
        return
    if reason := runner.refuse_command(check.value, str(folder)):
        work.unanswered[rule.name] = f"the safety checks refuse its command: {reason}"
        return
    done = run_limited(check.value, folder, check.timeout or runner.command_seconds)
    if done.code is None:
        work.unanswered[rule.name] = f"`{' '.join(check.value)}` {done.problem}"
    elif done.code < 0:
        work.unanswered[rule.name] = f"`{' '.join(check.value)}` was killed by signal {-done.code}"
    elif done.code:
        printed = done.output.decode("utf-8", errors="replace").replace(os.linesep, "\n")
        shown = runner.mask(printed)[-_OUTPUT_CHARS:].strip()
        work.block(rule, "", None, f"`{' '.join(check.value)}` ended with {done.code}: {shown}")


def _match_patterns(work: _Work, rules: Mapping[str, tuple[Rule, Check]], seconds: float) -> None:
    # LIMIT: the text of the whole change is sent at once; split it when a change passes some hundred megabytes.
    lines: dict[str, Sequence[Line]] = {}
    jobs = []
    for key, (rule, check) in rules.items():
        paths = _readable(work, rule, check, lines)
        if paths:
            wanted = [_source(check, path) for path in paths]
            jobs.append({"rule": key, "kind": check.kind, "pattern": check.value[0], "paths": wanted})
    if not jobs:
        return
    request = json.dumps({"seconds": seconds, "files": lines, "jobs": jobs}).encode()
    done = run_limited(
        [sys.executable, "-I", str(_MATCHER)], work.change.folder, _START_S + seconds * len(jobs), request
    )
    answers = {
        one["rule"]: one for one in map(json.loads, done.output.splitlines() if done.code == 0 else ())
    }
    for job in jobs:
        rule, check = rules[str(job["rule"])]
        _take_answer(work, rule, check, answers.get(rule.key), done)


def _readable(work: _Work, rule: Rule, check: Check, lines: dict[str, Sequence[Line]]) -> list[str]:
    """Load the text one rule needs: new lines to forbid a pattern, the whole file to require one."""
    change, ready = work.change, []
    for path in work.files[rule]:
        if path in change.deleted:
            continue
        source = _source(check, path)
        if source not in lines:
            content = change.read(path)
            if content is None or content.text is None:
                _report_unread(work, rule, path, content)
                continue
            lines[source] = change.new_lines(path) if check.kind == "forbid" else numbered(content.text)
        ready.append(path)
    return ready


def _report_unread(work: _Work, rule: Rule, path: str, content: Content | None) -> None:
    if content and content.is_too_large:
        work.unanswered[rule.name] = f"{path} is too large to read"
    elif content and content.is_unreadable:
        work.unanswered[rule.name] = f"{path} cannot be opened"


def _source(check: Check, path: str) -> str:
    return f"{check.kind}:{path}"


def _take_answer(
    work: _Work, rule: Rule, check: Check, answer: dict[str, Any] | None, done: Finished
) -> None:
    if answer is None:
        problem = done.problem or done.output[-200:].decode(errors="replace")
        work.unanswered[rule.name] = f"the pattern could not be checked: {problem}"
    elif "slow" in answer:
        work.unanswered[rule.name] = f"the pattern `{check.value[0]}` takes too long; write a simpler one"
    else:
        what = "has" if check.kind == "forbid" else "does not have"
        for source, line in answer["hits"]:
            work.block(rule, source.partition(":")[2], line, f"{what} `{check.value[0]}`")
