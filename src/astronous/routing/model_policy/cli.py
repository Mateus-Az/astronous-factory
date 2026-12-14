"""Command line for the model policy: choose, record, table and check.

Exit codes: 0 run, 1 refused input or policy, 2 wait. The parser is replaced so that a usage error
exits 1 and can never be mistaken for "wait".
"""

import argparse
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import NoReturn

from astronous.common import paths
from astronous.common.errors import AstronousError, ConfigError
from astronous.routing.model_policy.availability import load_availability
from astronous.routing.model_policy.chooser import RUN, DiffSummary, Request, choose
from astronous.routing.model_policy.history import Outcome, append_outcome, group_outcomes, read_history
from astronous.routing.model_policy.policy import BUNDLED_POLICY, Policy, load_policy

EXIT_WAIT = 2


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise ConfigError(f"{message}; run with --help")


def main(argv: Sequence[str] | None = None) -> int:
    """Run one command and return its exit code."""
    try:
        args = _build_parser().parse_args(argv)
        return int(args.command(args) or 0)
    except AstronousError as error:
        print(f"model_policy: {error}", file=sys.stderr)
        return 1


def _build_parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="model_policy", description="Pick provider, model and effort from measured results."
    )
    parser.add_argument(
        "--policy", type=Path, help="policy file (default: the user's config, else the bundled one)"
    )
    parser.add_argument("--history", type=Path, help="history file (default: under the data directory)")
    commands = parser.add_subparsers(dest="name", required=True, parser_class=_Parser)
    _add_choose(commands.add_parser("choose", help="decide how to run one task"))
    _add_record(commands.add_parser("record", help="append the result of a finished task"))
    commands.add_parser("table", help="show measured results per kind and role").set_defaults(command=_table)
    commands.add_parser("check", help="validate the policy file").set_defaults(command=_check)
    return parser


def _add_choose(parser: argparse.ArgumentParser) -> None:
    parser.set_defaults(command=_choose)
    parser.add_argument("--kind", required=True)
    parser.add_argument("--role", required=True)
    parser.add_argument("--risk")
    parser.add_argument("--task-id")
    parser.add_argument("--project", help="lets an account that ran this project recently win a near tie")
    parser.add_argument(
        "--account", help="the account the task already ran on; it keeps it while it has quota"
    )
    parser.add_argument("--attempt", type=int, default=1)
    parser.add_argument("--owner-requested", action="store_true")
    parser.add_argument("--diff-lines", type=int)
    parser.add_argument("--diff-files", type=int, default=0)
    parser.add_argument("--critical", action="store_true")
    parser.add_argument("--availability", type=Path, help="file mapping each provider to its accounts")


def _add_record(parser: argparse.ArgumentParser) -> None:
    parser.set_defaults(command=_record)
    for name in ("kind", "role", "provider", "model", "effort"):
        parser.add_argument(f"--{name}", required=True)
    parser.add_argument("--failed", action="store_true", help="the task did not pass on the first try")
    parser.add_argument("--task-id")
    parser.add_argument("--minutes", type=float)
    parser.add_argument("--tokens", type=float)


def _choose(args: argparse.Namespace) -> int:
    diff = None if args.diff_lines is None else DiffSummary(args.diff_lines, args.diff_files, args.critical)
    request = Request(
        args.kind,
        args.role,
        args.risk,
        args.task_id,
        args.attempt,
        args.owner_requested,
        diff,
        args.project,
        args.account,
    )
    availability = load_availability(args.availability) if args.availability else {}
    decision = choose(request, _policy(args), read_history(_history_path(args)), availability)
    print(json.dumps(decision.as_dict(), indent=2, sort_keys=True))
    return 0 if decision.action == RUN else EXIT_WAIT


def _record(args: argparse.Namespace) -> int:
    outcome = Outcome(
        kind=args.kind,
        role=args.role,
        provider=args.provider,
        model=args.model,
        effort=args.effort,
        first_try_ok=not args.failed,
        task_id=args.task_id,
        minutes=args.minutes,
        tokens=args.tokens,
    )
    append_outcome(_history_path(args), outcome)
    return 0


def _table(args: argparse.Namespace) -> int:
    history = read_history(_history_path(args))
    rows = []
    for kind, role in sorted({(outcome.kind, outcome.role) for outcome in history}):
        members = [outcome for outcome in history if (outcome.kind, outcome.role) == (kind, role)]
        rows.append(
            {"kind": kind, "role": role, "settings": [vars(stats) for stats in group_outcomes(members)]}
        )
    print(json.dumps(rows, indent=2, sort_keys=True))
    return 0


def _check(args: argparse.Namespace) -> int:
    _policy(args)
    print("policy ok")
    return 0


def _policy(args: argparse.Namespace) -> Policy:
    if args.policy:
        return load_policy(args.policy)
    configured = paths.config_path("model_policy", os.environ)
    return load_policy(configured if configured.exists() else BUNDLED_POLICY)


def _history_path(args: argparse.Namespace) -> Path:
    return args.history or paths.home(os.environ) / "model_policy" / "history.jsonl"
