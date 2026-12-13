"""Command line for metrics: wires settings, records, clock and randomness, then prints a report."""

import argparse
import json
import math
import random
import sys
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from astronous.common.clock import Clock
from astronous.common.errors import AstronousError, ConfigError
from astronous.common.files import write_json
from astronous.common.paths import config_path, home
from astronous.observability.metrics.compare import compare
from astronous.observability.metrics.forecast import ForecastQuery, forecast
from astronous.observability.metrics.model import Records
from astronous.observability.metrics.records import Selection, load_records, select
from astronous.observability.metrics.render import render_summary
from astronous.observability.metrics.settings import Settings, load_settings
from astronous.observability.metrics.summary import build_summary
from astronous.observability.metrics.timeline import finished_cycle

SIMULATION_SEED = 0
Handler = Callable[[argparse.Namespace, Records, Settings, float], dict[str, Any]]


def main(argv: Sequence[str] | None = None) -> int:
    """Run one command and return the exit code: 0 done, 1 refused."""
    args = _parser().parse_args(argv)
    try:
        settings = load_settings(config_path("metrics"))
        if args.now is not None and not math.isfinite(args.now):
            raise ConfigError(f"--now must be a number of seconds since the epoch, got {args.now}")
        clock: Clock = (lambda: args.now) if args.now is not None else time.time
        root = Path(args.root) if args.root else home() / "metrics"
        records = select(load_records(root, settings), _selection(args))
        report = HANDLERS[args.command](args, records, settings, clock())
        if args.command == "summary" and not args.no_write:
            write_json(root / settings.summary_file, report)
    except (AstronousError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(render_summary(report) if args.command == "summary" and not args.json else _as_json(report))
    return 0


def _summary(args: argparse.Namespace, records: Records, settings: Settings, now: float) -> dict[str, Any]:
    return build_summary(records, settings, now, args.window_hours)


def _bottleneck(args: argparse.Namespace, records: Records, settings: Settings, now: float) -> dict[str, Any]:
    summary = build_summary(records, settings, now, args.window_hours)
    return {"bottleneck": summary["bottleneck"], "ranking": summary["bottleneck_ranking"]}


def _forecast(args: argparse.Namespace, records: Records, settings: Settings, now: float) -> dict[str, Any]:
    query = ForecastQuery(args.item, args.stage, args.queue, args.slots, args.label_value)
    return forecast(records.items, settings, now, query, random.Random(SIMULATION_SEED))


def _compare(args: argparse.Namespace, records: Records, settings: Settings, _: float) -> dict[str, Any]:
    finished = [(i, c) for i in records.items if (c := finished_cycle(i, settings))]
    return compare(finished, settings, _parse_time(args.cut))


HANDLERS: dict[str, Handler] = {
    "summary": _summary,
    "bottleneck": _bottleneck,
    "forecast": _forecast,
    "compare": _compare,
}


def _as_json(report: dict[str, Any]) -> str:
    return json.dumps(report, ensure_ascii=False, indent=2)


def _selection(args: argparse.Namespace) -> Selection:
    return Selection(args.include_rehearsal, dict(_label(text) for text in args.label))


def _label(text: str) -> tuple[str, str]:
    key, separator, value = text.partition("=")
    if not separator or not key:
        raise ConfigError(f"--label expects KEY=VALUE, got {text!r}")
    return key, value


def _parse_time(text: str) -> float:
    """Read epoch seconds or an ISO 8601 date; a date without a zone is UTC, whatever the machine's zone."""
    try:
        moment = float(text)
    except ValueError:
        moment = _iso_seconds(text)
    if not math.isfinite(moment):
        raise ConfigError(f"--cut must be epoch seconds or an ISO 8601 date, got {text!r}")
    return moment


def _iso_seconds(text: str) -> float:
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as error:
        raise ConfigError(f"--cut must be epoch seconds or an ISO 8601 date, got {text!r}") from error
    return (parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)).timestamp()


def _window(text: str) -> float | None:
    return None if text == "all" else float(text)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="metrics", description="Where time goes, the bottleneck and forecasts."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for name in HANDLERS:
        command = commands.add_parser(name)
        command.add_argument("--root", help="data directory (default: $ASTRONOUS_HOME/metrics)")
        command.add_argument("--now", type=float, help="epoch seconds, to replay a past moment")
        command.add_argument("--window-hours", type=_window, default=None, help="hours back, or 'all'")
        command.add_argument("--include-rehearsal", action="store_true")
        command.add_argument("--label", action="append", default=[], metavar="KEY=VALUE")
        command.add_argument("--json", action="store_true")
        _add_specific(name, command)
    return parser


def _add_specific(name: str, command: argparse.ArgumentParser) -> None:
    if name == "summary":
        command.add_argument("--no-write", action="store_true", help="do not write the summary file")
    if name == "forecast":
        command.add_argument("--item")
        command.add_argument("--stage")
        command.add_argument("--queue", type=int)
        command.add_argument("--slots", type=int)
        command.add_argument("--label-value", help="value of the forecast_label to narrow the history")
    if name == "compare":
        command.add_argument("--cut", required=True, help="epoch seconds or ISO 8601")
