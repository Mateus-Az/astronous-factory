"""Command line of the code host connector: one cycle, a plan, a loop, and the files of a factory without coordinator."""

import argparse
import json
import os
import re
import signal
import sys
import threading
import time
from collections.abc import Callable, Sequence
from contextlib import nullcontext
from pathlib import Path

from astronous.common.errors import AstronousError
from astronous.common.files import read_json
from astronous.common.paths import config_path, home
from astronous.delivery.host.assemble import build_connector
from astronous.delivery.host.connector import Connector, Report
from astronous.delivery.host.folder import FolderFactory
from astronous.delivery.host.model import Delivery, HostError, delivery_from
from astronous.delivery.host.secret import read_secret
from astronous.delivery.host.settings import Settings, load_settings
from astronous.delivery.host.webhook import Doorbell

SHORTEST_PAUSE = 5.0
"""Between two cycles of `watch`, however often the doorbell rings."""
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def main(argv: Sequence[str] | None = None) -> int:
    """Run one command and return the exit code: 0 done, 1 something could not be done."""
    args = _parser().parse_args(argv)
    try:
        settings = load_settings(args.config or config_path("host"), args.project)
        root = home() / "host" / settings.project
        command: Callable[[argparse.Namespace, Settings, Path], int] = args.run
        return command(args, settings, root)
    except (AstronousError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


def _deliver(args: argparse.Namespace, settings: Settings, root: Path) -> int:
    raw = read_json(args.file) if args.file else {}
    if not isinstance(raw, dict):
        raise HostError(f"{args.file} must hold one JSON object")
    given = {name: getattr(args, name) for name in ("title", "result", "note", "commit", "summary")}
    chosen = {name: value for name, value in given.items() if value is not None}
    delivery: Delivery = delivery_from({"title": "", **raw, **chosen, "request": args.request})
    FolderFactory(root).deliver(delivery)
    print(f"{delivery.request}: kept; `plan {settings.project}` shows what would be sent")
    return 0


def _plan(args: argparse.Namespace, settings: Settings, root: Path) -> int:
    report = _connector(settings, root).plan()
    _show(report, args.json)
    return 0


def _sync(args: argparse.Namespace, settings: Settings, root: Path) -> int:
    report = _connector(settings, root).cycle()
    _show(report, args.json)
    return 1 if report.problems else 0


def _watch(args: argparse.Namespace, settings: Settings, root: Path) -> int:
    connector = _connector(settings, root)
    stop, bell = threading.Event(), threading.Event()

    def finish(*_: object) -> None:
        stop.set()
        bell.set()

    for name in (signal.SIGINT, signal.SIGTERM):
        signal.signal(name, finish)
    hook = settings.webhook
    with Doorbell(hook, read_secret(hook.secret, os.environ), bell.set) if hook else nullcontext():
        while not stop.is_set():
            report = connector.cycle()
            _show(report, args.json)
            bell.wait(max(0.0, report.retry_at - time.time(), 0.0 if report.more else settings.poll))
            bell.clear()
            stop.wait(min(SHORTEST_PAUSE, settings.poll))
    return 0


def _events(args: argparse.Namespace, settings: Settings, root: Path) -> int:
    for event in FolderFactory(root).events():
        if args.json:
            print(json.dumps(event, sort_keys=True))
            continue
        said = event["reason"] or event["title"] or event["text"]
        who = event["person"] or event["author"]
        print(_line(f"{event['at']:20} {event['kind']:10} {event['request']}  {who}  {said}"))
    return 0


def _connector(settings: Settings, root: Path) -> Connector:
    return build_connector(settings, FolderFactory(root), root, os.environ, time.time)


def _show(report: Report, as_json: bool) -> None:
    if as_json:
        steps = [vars(step) for step in report.steps]
        print(json.dumps({**vars(report), "steps": steps}, sort_keys=True), flush=True)
        return
    for step in report.steps:
        print(
            _line(f"{'sent' if report.sent else 'would send'}: {step.kind} {step.request} -> {step.target}")
        )
        if not report.sent:
            print("\n".join(f"    {_line(line)}" for line in (step.title, *step.body.splitlines()) if line))
    for problem in report.problems:
        print(_line(f"problem: {problem}"), file=sys.stderr)
    mode = "" if report.sent else "; sending is off (`send: false`)" if report.steps else ""
    print(f"{report.events} new event(s), {len(report.steps)} write(s){mode}", flush=True)


def _line(text: str) -> str:
    return _CONTROL.sub(" ", text)[:400]


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m astronous.delivery.host", description=__doc__)
    parser.add_argument("--config", type=Path, help="default: $ASTRONOUS_HOME/config/host.yaml")
    commands = parser.add_subparsers(required=True)
    described: dict[str, tuple[Callable[[argparse.Namespace, Settings, Path], int], str]] = {
        "plan": (_plan, "show every write that is missing; calls nobody"),
        "sync": (_sync, "read the host once and, if `send` is true, write what is missing"),
        "watch": (_watch, "repeat `sync` until stopped"),
        "events": (_events, "list what arrived from the host"),
        "deliver": (_deliver, "say what the host should show about a request"),
    }
    for name, (run, description) in described.items():
        command = commands.add_parser(name, help=description, description=description)
        command.set_defaults(run=run)
        command.add_argument("project")
        if name == "deliver":
            _add_delivery(command)
        else:
            command.add_argument("--json", action="store_true")
    return parser


def _add_delivery(command: argparse.ArgumentParser) -> None:
    command.add_argument("request")
    command.add_argument("--file", type=Path, help="JSON with any of the fields below, and `evidence`")
    for name in ("title", "note", "commit", "summary"):
        command.add_argument(f"--{name}")
    command.add_argument("--result", choices=["pending", "passed", "failed"])
