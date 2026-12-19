"""Command line of notices: read what waits, tell people, show the ledger."""

import argparse
import json
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any, TextIO

from astronous.common.clock import Clock, system_clock
from astronous.common.errors import AstronousError, ConfigError
from astronous.common.paths import home
from astronous.observability.notices import service, store
from astronous.observability.notices.model import Delivery, Item, Matter
from astronous.observability.notices.settings import load_settings
from astronous.observability.notices.store import Layout

EXIT_USAGE = 2
EXIT_PARTIAL = 3
MAX_INPUT_BYTES = 5_000_000


def main(
    argv: Sequence[str] | None = None,
    environ: Mapping[str, str] = os.environ,
    stdin: TextIO | None = None,
    clock: Clock = system_clock,
) -> int:
    """Run one subcommand and print a JSON report. Exit 2 is bad input; exit 3 means a delivery failed."""
    args = _parser().parse_args(argv)
    try:
        settings = load_settings(environ, clock=clock)
        layout = Layout(Path(args.state_dir) if args.state_dir else home(environ) / "notices")
        now = args.now if args.now is not None else clock()
        if args.command == "run":
            text = (
                (stdin or sys.stdin).read(MAX_INPUT_BYTES)
                if args.waiting == "-"
                else _read(Path(args.waiting))
            )
            report = service.notify(settings, layout, parse_matters(text), now, args.dry_run)
        elif args.command == "test":
            report = _test(settings, args.person, now)
        else:
            print(
                json.dumps(
                    {"entries": [asdict(entry) for _, entry in sorted(store.load(layout).entries.items())]},
                    indent=2,
                )
            )
            return 0
    except (AstronousError, OSError) as error:
        print(f"notices: {error}", file=sys.stderr)
        return EXIT_USAGE
    print(json.dumps(asdict(report), indent=2, sort_keys=True))
    return EXIT_PARTIAL if report.failed else 0


def parse_matters(text: str) -> list[Matter]:
    """Read a JSON list of `{reason, person, project, summary, urgent, since}`.

    Raises:
        ConfigError: The text is not a list of objects with the required fields.
    """
    try:
        raw = json.loads(text) if text.strip() else []
    except ValueError as error:
        raise ConfigError(f"the list of matters is not JSON: {error}") from error
    if isinstance(raw, dict) and isinstance(raw.get("matters"), list):
        raw = raw["matters"]
    if not isinstance(raw, list):
        raise ConfigError("the list of matters must be a JSON list")
    return [_matter(entry) for entry in raw]


def _matter(entry: Any) -> Matter:
    if not isinstance(entry, dict) or not all(
        isinstance(entry.get(key), str) and entry[key] for key in ("reason", "person")
    ):
        raise ConfigError("each matter needs `reason` and `person` as text")
    since, urgent = entry.get("since", 0), entry.get("urgent", False)
    if isinstance(since, bool) or not isinstance(since, int | float) or not isinstance(urgent, bool):
        raise ConfigError(f"matter {entry['reason']}: `since` must be a number and `urgent` true or false")
    return Matter(
        entry["reason"],
        entry["person"],
        str(entry.get("project", "")),
        str(entry.get("summary", "")),
        urgent,
        float(since),
    )


def _read(path: Path) -> str:
    with path.open("rb") as stream:
        return stream.read(MAX_INPUT_BYTES).decode("utf-8", errors="replace")


def _test(settings: Any, person: str, now: float) -> service.Report:
    if person not in settings.people:
        raise ConfigError(f"{person!r} is not in `people`")
    probe = Delivery(
        person, (Item("test", "astronous", "A test notice; nothing waits for you.", now, ""),), 0, False
    )
    error = service.try_channels(settings, probe, now)
    return service.Report(sent=() if error else ("test",), failed=(f"{person}: {error}",) if error else ())


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="notices", description="Tell a person what waits for them, once per reason."
    )
    parser.add_argument("--state-dir", help="where the ledger lives (default: $ASTRONOUS_HOME/notices)")
    parser.add_argument(
        "--now", type=float, help="seconds since the epoch to use instead of the clock, to replay a moment"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser(
        "run", help="tell people about the matters in a JSON list (a file, or - for stdin)"
    )
    run.add_argument("waiting")
    run.add_argument("--dry-run", action="store_true", help="show what would be sent; send and save nothing")
    test = commands.add_parser("test", help="send a test notice through the channels of a person")
    test.add_argument("person")
    commands.add_parser("status", help="show what the ledger remembers")
    return parser
