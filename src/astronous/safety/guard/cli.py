"""Command line: `evaluate`, `audit`, `hook` and `insistent`. All wiring happens here."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from astronous.common.errors import AstronousError
from astronous.safety.guard.audit import audit_log
from astronous.safety.guard.runtime import Guard
from astronous.safety.guard.toolcalls import event_from_tool_call

EXIT_ALLOWED, EXIT_DENIED, EXIT_FAILED = 0, 1, 2
HOOK_DENIED = 2
"""A hook that exits with this code makes the calling agent stop the action and read standard error."""

_FIELD_OPTIONS = {
    "command": "command",
    "path": "path",
    "action": "action",
    "task": "task",
    "role": "role",
    "dir": "current_dir",
    "branch": "current_branch",
}
_SCOPE_OPTIONS = {"worktree": "worktree", "delivery": "delivery", "allowed_branch": "allowed_branch"}


@dataclass(frozen=True)
class Streams:
    stdin: TextIO
    stdout: TextIO
    stderr: TextIO


def main(argv: Sequence[str] | None = None) -> int:
    """Run a command and return the exit code: 0 allowed, 1 denied (or infractions found), 2 bad input."""
    return run(argv, Guard(), Streams(sys.stdin, sys.stdout, sys.stderr))


def run(argv: Sequence[str] | None, guard: Guard, streams: Streams) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.subcommand == "hook":
            return _hook(args, guard, streams)
        if args.subcommand == "audit":
            return _audit(args, guard, streams)
        if args.subcommand == "insistent":
            print(json.dumps(guard.insistent_tasks(args.window)), file=streams.stdout)
            return EXIT_ALLOWED
        return _evaluate(args, guard, streams)
    except (AstronousError, OSError) as error:
        print(f"error: {error}", file=streams.stderr)
        return EXIT_FAILED


def _evaluate(args: argparse.Namespace, guard: Guard, streams: Streams) -> int:
    event = _event_from_options(args, _read_event_text(args, streams))
    decision = guard.check(event)
    print(json.dumps(decision.to_dict(), ensure_ascii=False), file=streams.stdout)
    return EXIT_ALLOWED if decision.allowed else EXIT_DENIED


def _audit(args: argparse.Namespace, guard: Guard, streams: Streams) -> int:
    base = _event_from_options(args, "{}")
    with Path(args.log).open(encoding="utf-8", errors="replace", newline="\n") as lines:
        report = audit_log(lines, guard, base or {})
    print(json.dumps(report.to_dict(), ensure_ascii=False), file=streams.stdout)
    return EXIT_DENIED if report.infractions else EXIT_ALLOWED


def _hook(args: argparse.Namespace, guard: Guard, streams: Streams) -> int:
    """Answer a tool-call hook. Any trouble reading the call allows it, so a broken hook never stops an agent."""
    try:
        payload = json.loads(streams.stdin.read())
        policy = guard.policy()
        event = event_from_tool_call(payload, policy.hook_keys, policy) if isinstance(payload, dict) else None
    except (ValueError, RecursionError, AstronousError, OSError):
        return EXIT_ALLOWED
    if event is None:
        return EXIT_ALLOWED
    task = args.task or guard.environ.get("ASTRONOUS_TASK", "")
    decision = guard.check({**event, "task": task})
    if decision.allowed or decision.violation is None:
        return EXIT_ALLOWED
    print(
        f"guard ({decision.violation.rule}): {decision.violation.reason}. {decision.violation.alternative}",
        file=streams.stderr,
    )
    return HOOK_DENIED


def _read_event_text(args: argparse.Namespace, streams: Streams) -> str:
    if args.input:
        return Path(args.input).read_text(encoding="utf-8")
    if args.command or args.path:
        return "{}"
    return streams.stdin.read()


def _event_from_options(args: argparse.Namespace, text: str) -> dict[str, Any] | None:
    """Overlay the command-line options on the JSON event. Broken JSON returns `None`: the guard then fails open."""
    try:
        event = json.loads(text) if text.strip() else {}
    except ValueError:
        return None
    if not isinstance(event, dict):
        return None
    for option, key in _FIELD_OPTIONS.items():
        value = getattr(args, option, None)
        if value:
            event[key] = value
    scope = dict(event.get("scope") or {})
    scope.update(
        {key: getattr(args, option) for option, key in _SCOPE_OPTIONS.items() if getattr(args, option, None)}
    )
    if getattr(args, "temp", None):
        scope["temporary"] = args.temp
    event["scope"] = scope
    return event


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="astronous-guard", description="Block forbidden actions before they run."
    )
    sub = parser.add_subparsers(dest="subcommand", required=True)
    evaluate = sub.add_parser("evaluate", help="judge one event: JSON on stdin, --input, or --command/--path")
    evaluate.add_argument("--input", help="file with the event as JSON")
    _add_event_options(evaluate)
    audit = sub.add_parser("audit", help="replay an agent log; exit 1 if anything would have been denied")
    audit.add_argument("log")
    _add_event_options(audit)
    hook = sub.add_parser("hook", help="answer a tool-call hook on stdin; exit 2 denies")
    hook.add_argument("--task", default="")
    insistent = sub.add_parser("insistent", help="list tasks denied the same rule again and again")
    insistent.add_argument("--window", type=int, default=None, help="seconds; default from the policy")
    return parser


def _add_event_options(parser: argparse.ArgumentParser) -> None:
    for option in (*_FIELD_OPTIONS, *(name for name in _SCOPE_OPTIONS)):
        parser.add_argument(f"--{option.replace('_', '-')}")
    parser.add_argument("--temp", action="append", help="temporary folder the task may use; repeatable")
