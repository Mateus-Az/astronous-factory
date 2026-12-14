"""Command line of the loop guard. Reads one JSON event, prints one JSON verdict.

`record` and `check` are meant for agent hooks, so a malformed event or an unreadable state answers "follow" with a
diagnostic and exits 0; only a broken configuration file is an error (exit 2).
"""

import argparse
import json
import os
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import TextIO

from astronous.common.clock import Clock
from astronous.common.errors import AstronousError
from astronous.common.paths import config_path, home
from astronous.safety.loop_guard.config import Config, load_config
from astronous.safety.loop_guard.guard import LoopGuard
from astronous.safety.loop_guard.model import Event, Verdict
from astronous.safety.loop_guard.store import StateStore

KILL_SWITCH = "ASTRONOUS_LOOP_GUARD"
OFF_VALUES = ("0", "off", "false", "no")


def _days(text: str) -> float:
    days = float(text)
    if not 0 <= days < float("inf"):
        raise argparse.ArgumentTypeError("must be zero or more")
    return days


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="loop_guard", description=__doc__)
    parser.add_argument(
        "--config", type=Path, help="settings file; default: the user's loop_guard.yaml, if any"
    )
    parser.add_argument(
        "--state-dir", type=Path, help="where state is kept; default: $ASTRONOUS_HOME/loop_guard"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for name, text in (
        ("record", "add a finished step"),
        ("check", "judge the history"),
        ("precheck", "judge the next call"),
    ):
        command = commands.add_parser(name, help=text)
        command.add_argument("--event", default="-", help="JSON file with the event, or - for standard input")
        if name != "record":
            command.add_argument("--worktree", type=Path, help="the agent's git working copy")
    commands.add_parser("finish", help="forget the resumption counts of a task").add_argument(
        "--task", required=True
    )
    clean = commands.add_parser("clean", help="list idle agent state; remove it with --apply")
    clean.add_argument("--days", type=_days, help="idle time; default: the configured retention")
    clean.add_argument("--apply", action="store_true", help="remove the listed files")
    return parser


def _load_settings(arguments: argparse.Namespace, environ: Mapping[str, str]) -> Config:
    user_file = arguments.config
    if user_file is None and config_path("loop_guard", environ).exists():
        user_file = config_path("loop_guard", environ)
    config = load_config(user_file)
    if environ.get(KILL_SWITCH, "").lower() in OFF_VALUES:
        config = replace(config, enabled=False)
    return config


def _read_event(source: str, stdin: TextIO) -> Event | Verdict:
    try:
        text = stdin.read() if source == "-" else Path(source).read_text(encoding="utf-8")
        return Event.from_mapping(json.loads(text))
    except (OSError, ValueError, RecursionError, AstronousError) as error:
        return Verdict(diagnostic=f"event unreadable, following: {error}")


def _judge(guard: LoopGuard, arguments: argparse.Namespace, stdin: TextIO) -> Verdict:
    event = _read_event(arguments.event, stdin)
    if isinstance(event, Verdict):
        return event
    if arguments.command == "record":
        return guard.record(event)
    judge = guard.check if arguments.command == "check" else guard.precheck
    return judge(event, arguments.worktree)


def _clean(store: StateStore, config: Config, arguments: argparse.Namespace, stdout: TextIO) -> None:
    idle = store.idle_files(config.retention_days if arguments.days is None else arguments.days)
    removed = store.remove(idle) if arguments.apply else 0
    for path in idle:
        print(path, file=stdout)
    print(f"{len(idle)} idle, {removed} removed", file=stdout)


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    clock: Clock = time.time,
) -> int:
    """Run one command. Returns the exit code: 0 done, 1 unreadable state, 2 broken configuration."""
    environ = os.environ if environ is None else environ
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    arguments = _parser().parse_args(argv)
    try:
        config = _load_settings(arguments, environ)
    except AstronousError as error:
        print(f"loop_guard: {error}", file=sys.stderr)
        return 2
    store = StateStore(arguments.state_dir or home(environ) / "loop_guard", clock)
    try:
        if arguments.command == "finish":
            LoopGuard(store, config, clock).finish(arguments.task)
        elif arguments.command == "clean":
            _clean(store, config, arguments, stdout)
        else:
            verdict = _judge(LoopGuard(store, config, clock), arguments, stdin)
            print(json.dumps(verdict.to_dict(), ensure_ascii=False), file=stdout)
    except (AstronousError, OSError) as error:
        print(f"loop_guard: {error}", file=sys.stderr)
        return 1
    return 0
