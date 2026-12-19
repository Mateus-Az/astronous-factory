"""The `usage` command line: collect, record, summary, forecast and estimate. Prints JSON.

Wires the pure modules to the files and the clock; it holds no rule of its own.
Exit codes: 0 done, 1 bad input or configuration, 2 an account is critical or exhausted (`--fail-on-critical`).
"""

import argparse
import json
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from astronous.common import files, paths
from astronous.common.clock import Clock, system_clock
from astronous.common.errors import AstronousError, ConfigError
from astronous.routing.usage.forecast import AccountForecast, forecast, use_order
from astronous.routing.usage.model import Reading, Run
from astronous.routing.usage.quota import attribute, merge_readings
from astronous.routing.usage.report import estimate, summarize
from astronous.routing.usage.runs import build_runs, merge_runs
from astronous.routing.usage.settings import Settings, load_settings
from astronous.routing.usage.sources import read_source
from astronous.routing.usage.store import UsageStore, scrub

PROBLEM_STATUSES = ("critical", "exhausted")
_PROBLEM_EXIT = 2


@dataclass(frozen=True)
class _Context:
    settings: Settings
    store: UsageStore
    now: float
    args: argparse.Namespace


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> Any:
        raise ConfigError(f"{message}; run with --help")


def main(
    argv: Sequence[str] | None = None,
    *,
    clock: Clock = system_clock,
    environ: Mapping[str, str] = os.environ,
    out: TextIO | None = None,
) -> int:
    """Run one command and print its JSON result. Returns the exit code."""
    stream = out or sys.stdout
    try:
        args = _parser().parse_args(argv)
        if args.config and not Path(args.config).is_file():
            raise ConfigError(
                f"{args.config} does not exist; check the --config path or omit it for defaults"
            )
        user_file = Path(args.config) if args.config else paths.config_path("usage", environ)
        now = args.now if args.now is not None else clock()
        context = _Context(load_settings(user_file), UsageStore(paths.home(environ) / "usage"), now, args)
        payload, code = _COMMANDS[args.command](context)
    except (AstronousError, PermissionError) as error:
        payload, code = {"error": str(error)}, 1
    stream.write(json.dumps(payload, ensure_ascii=False) + "\n")
    return code


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="usage", description="Tokens, quota and time per task, model and account.")
    parser.add_argument("--config", help="usage configuration file (default: the user's config directory)")
    parser.add_argument("--now", type=float, help="seconds since the epoch, for replaying a moment")
    commands = parser.add_subparsers(dest="command", required=True)
    collect = commands.add_parser("collect", help="read the logs and update the stored runs and readings")
    collect.add_argument("--hours", type=float, default=24, help="how far back to read logs")
    collect.add_argument("--input", help="JSON file with extra `runs` and `readings`")
    record = commands.add_parser("record", help="store quota readings from a JSON file")
    record.add_argument("--input", required=True)
    summary = commands.add_parser("summary", help="totals by task, model, account and kind")
    summary.add_argument("--hours", type=float, default=24)
    forecasting = commands.add_parser("forecast", help="when each quota window reaches its ceiling")
    forecasting.add_argument("--fail-on-critical", action="store_true")
    estimating = commands.add_parser("estimate", help="what a run like this one usually costs")
    for name in ("provider", "account", "model", "effort", "kind"):
        estimating.add_argument(f"--{name}")
    return parser


def _collect(context: _Context) -> tuple[dict[str, Any], int]:
    settings, store, since = context.settings, context.store, context.now - context.args.hours * 3600
    calls, readings = [], []
    for spec in settings.sources:
        found_calls, found_readings = read_source(spec, since)
        calls += found_calls
        readings += found_readings
    given_runs, given_readings = _read_input(context.args.input)
    kinds = files.read_json(settings.kinds_file, {}) if settings.kinds_file else {}
    runs = build_runs(calls, settings.prices, kinds, settings.idle_gap_seconds) + given_runs
    keep_after = context.now - settings.quota.retention_days * 86400
    with store.locked():
        stored_readings = merge_readings(
            store.load_readings(), [*(scrub(item) for item in readings), *given_readings], keep_after
        )
        stored_runs = merge_runs(store.load_runs(), [scrub(run) for run in runs])
        stored_runs = attribute(stored_runs, stored_readings, settings.quota.main_window)
        store.save_runs(stored_runs)
        store.save_readings(stored_readings)
    return {"runs": len(stored_runs), "readings": len(stored_readings), "directory": str(store.directory)}, 0


def _record(context: _Context) -> tuple[dict[str, Any], int]:
    _, given = _read_input(context.args.input)
    keep_after = context.now - context.settings.quota.retention_days * 86400
    with context.store.locked():
        stored = merge_readings(context.store.load_readings(), given, keep_after)
        context.store.save_readings(stored)
    return {"readings": len(stored)}, 0


def _summary(context: _Context) -> tuple[dict[str, Any], int]:
    hours = context.args.hours
    runs = [run for run in context.store.load_runs() if run.end >= context.now - hours * 3600]
    report = summarize(runs, context.now, hours / 24)
    context.store.save_report("summary.json", report)
    return report, 0


def _forecast(context: _Context) -> tuple[dict[str, Any], int]:
    accounts = _forecast_accounts(context)
    rules = context.settings.quota
    report = {
        "generated_at": int(context.now),
        "accounts": [item.to_dict() for item in accounts],
        "order": use_order(accounts, rules),
    }
    context.store.save_report("forecast.json", report)
    problem = any(item.status in PROBLEM_STATUSES for item in accounts)
    return report, _PROBLEM_EXIT if context.args.fail_on_critical and problem else 0


def _estimate(context: _Context) -> tuple[dict[str, Any], int]:
    args = context.args
    headroom = _headroom(_forecast_accounts(context), args.provider, args.account, context.settings)
    runs = context.store.load_runs()
    result = estimate(runs, headroom, provider=args.provider, account=args.account, model=args.model,
                      effort=args.effort, kind=args.kind)  # fmt: skip
    return result, 0


def _forecast_accounts(context: _Context) -> list[AccountForecast]:
    rules = context.settings.quota
    return forecast(context.store.load_readings(), context.store.load_runs(), rules, context.now)


def _headroom(
    accounts: list[AccountForecast], provider: str | None, account: str | None, settings: Settings
) -> float | None:
    window = settings.quota.main_window
    for item in accounts:
        if item.used_pct is None or item.renewed_since_read:
            continue
        if item.window == window and (item.provider, item.account) == (provider, account):
            return max(0.0, item.ceiling_pct - item.used_pct)
    return None


def _read_input(name: str | None) -> tuple[list[Run], list[Reading]]:
    if not name:
        return [], []
    path = Path(name)
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
        runs = [Run.from_dict(item) for item in document.get("runs", [])]
        readings = [Reading.from_dict(item) for item in document.get("readings", [])]
    except OSError as error:
        raise ConfigError(f"cannot read {path}: {error.strerror}; check the --input path") from error
    except (ValueError, AttributeError) as error:
        raise ConfigError(
            f"{path} is not a valid usage input: {error}; expected {{runs: [], readings: []}}"
        ) from error
    return [scrub(run) for run in runs], [scrub(reading) for reading in readings]


_COMMANDS = {
    "collect": _collect,
    "record": _record,
    "summary": _summary,
    "forecast": _forecast,
    "estimate": _estimate,
}
