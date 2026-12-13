"""Command line of signals: poll the sources, take facts from a file or pipe, close a request, show the open ones."""

import argparse
import json
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from pathlib import Path
from typing import TextIO

from astronous.common.clock import Clock, system_clock
from astronous.common.errors import AstronousError
from astronous.common.paths import home
from astronous.observability.signals import service, store
from astronous.observability.signals.facts import parse_batch
from astronous.observability.signals.model import OPEN
from astronous.observability.signals.settings import load_settings
from astronous.observability.signals.store import Layout

EXIT_USAGE = 2
EXIT_PARTIAL = 3


def main(
    argv: Sequence[str] | None = None,
    environ: Mapping[str, str] = os.environ,
    stdin: TextIO | None = None,
    clock: Clock = system_clock,
) -> int:
    """Run one subcommand and print a JSON report. Exit 2 is bad input; exit 3 means a source failed but the rest ran."""
    args = _parser().parse_args(argv)
    try:
        settings = load_settings(environ)
        layout = Layout(Path(args.state_dir) if args.state_dir else home(environ) / "signals")
        now = args.now if args.now is not None else clock()
        if args.command == "poll":
            report = service.poll(settings, layout, now)
        elif args.command == "ingest":
            text = (
                (stdin or sys.stdin).read()
                if args.file == "-"
                else Path(args.file).read_text(encoding="utf-8")
            )
            report = service.ingest(settings, layout, [parse_batch(text, now, settings.max_facts)], now)
        elif args.command == "close":
            report = service.close(settings, layout, args.request_id, now)
        else:
            return _status(layout)
    except (AstronousError, OSError) as error:
        print(f"signals: {error}", file=sys.stderr)
        return EXIT_USAGE
    print(json.dumps(asdict(report), indent=2, sort_keys=True))
    return EXIT_PARTIAL if report.errors else 0


def _status(layout: Layout) -> int:
    ledger = store.load(layout)
    rows = [
        {
            "cause": case.cause,
            "request_id": case.request_id,
            "occurrences": case.occurrences,
            "regressions": case.regressions,
        }
        for _, case in sorted(ledger.cases.items())
        if case.status == OPEN
    ]
    print(json.dumps({"open": rows}, indent=2, sort_keys=True))
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="signals", description="Turn outside facts into at most one open request per cause."
    )
    parser.add_argument(
        "--state-dir", help="where the ledger and the outbox live (default: $ASTRONOUS_HOME/signals)"
    )
    parser.add_argument(
        "--now", type=float, help="seconds since the epoch to use instead of the clock, to replay a moment"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("poll", help="read every source that is due")
    ingest = commands.add_parser("ingest", help="read facts from a file, or - for the standard input")
    ingest.add_argument("file")
    close = commands.add_parser("close", help="mark the request of a cause closed")
    close.add_argument("request_id")
    commands.add_parser("status", help="list the open causes")
    return parser
