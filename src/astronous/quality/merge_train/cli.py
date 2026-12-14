"""The `merge_train` command line. Wires the train from configuration and prints JSON; holds no rule."""

import argparse
import json
from collections.abc import Callable, Sequence
from dataclasses import asdict
from functools import partial
from pathlib import Path
from typing import Any

from astronous.common import paths
from astronous.common.clock import Clock, system_clock
from astronous.common.errors import AdapterError, AstronousError, ConfigError
from astronous.quality.merge_train.candidates import read_candidates
from astronous.quality.merge_train.model import Batch
from astronous.quality.merge_train.runner import CommandRunner
from astronous.quality.merge_train.settings import load_settings
from astronous.quality.merge_train.train import ExitCode, MergeTrain, Outcome

_DESCRIPTION = """Merges delivered branches in tested batches and stops at approval.
  plan                             what would enter now and why the rest waits
  assemble [--lane K]              continue a stopped batch or start a new one; call it once per lane
  resume N                         the same for one batch; on a held batch, try the same work again
  status [N]
  approve N [--by NAME]            without --by, only say what would happen
  reject N --reason TEXT [--branches ID ...]
Exit codes: 0 done, 1 refused or failed, 2 machine failure (run again to resume), 3 only approval is left."""
_RECENT = 10

Result = tuple[ExitCode, Any]


def main(argv: Sequence[str] | None = None, clock: Clock = system_clock) -> int:
    """Run one command, print its result as JSON and return the exit code listed in the help."""
    args = _parser().parse_args(argv)
    try:
        code, payload = _COMMANDS[args.command](args, _build_train(args, clock))
    except (AdapterError, OSError) as error:
        code, payload = ExitCode.MACHINE_FAILED, {"message": str(error)}
    except AstronousError as error:
        code, payload = ExitCode.REFUSED, {"message": str(error)}
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return int(code)


def _build_train(args: argparse.Namespace, clock: Clock) -> MergeTrain:
    state_dir = args.state or paths.home() / "merge_train"
    settings = load_settings(args.config or paths.config_path("merge_train"), state_dir)
    if args.command in ("assemble", "resume") and not settings.runner:
        raise ConfigError("merge_train.runner is empty; set the command that builds and tests a commit")
    runner = CommandRunner(settings.runner, settings.runner_timeout_s, state_dir / "logs")
    return MergeTrain(settings, state_dir, partial(read_candidates, settings.candidates_file), runner, clock)


def _parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", type=Path, help="default: $ASTRONOUS_HOME/config/merge_train.yaml")
    common.add_argument("--state", type=Path, help="data directory (default: $ASTRONOUS_HOME/merge_train)")
    parser = argparse.ArgumentParser(
        prog="merge_train", description=_DESCRIPTION, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", required=True)
    add = partial(commands.add_parser, parents=[common])
    add("plan")
    add("assemble").add_argument("--lane", type=int)
    add("resume").add_argument("number", type=int)
    add("status").add_argument("number", type=int, nargs="?")
    approve = add("approve")
    approve.add_argument("number", type=int)
    approve.add_argument("--by", default="")
    reject = add("reject")
    reject.add_argument("number", type=int)
    reject.add_argument("--reason", required=True)
    reject.add_argument("--branches", nargs="+", default=[])
    return parser


def _plan(args: argparse.Namespace, train: MergeTrain) -> Result:
    plan = train.plan()
    batches = [
        {"track": item.track, "branches": [one.id for one in item.candidates]} for item in plan.batches
    ]
    waiting = {item.id: item.reason for item in plan.waiting}
    return ExitCode.DONE, {"base": plan.base, "batches": batches, "waiting": waiting}


def _status(args: argparse.Namespace, train: MergeTrain) -> Result:
    if args.number:
        return ExitCode.DONE, train.get(args.number).to_dict()
    return ExitCode.DONE, [_summary(batch) for batch in train.recent(_RECENT)]


def _report(outcome: Outcome) -> Result:
    batch = _summary(outcome.batch) if outcome.batch else None
    return outcome.code, {"message": outcome.message, "batch": batch}


def _summary(batch: Batch) -> dict[str, Any]:
    """Keep what a person decides on: names and reasons, without excerpts or stack commits."""
    whole = asdict(batch)
    kept = (
        "number",
        "track",
        "lane",
        "state",
        "parent",
        "reason",
        "infrastructure_error",
        "approved_by",
        "runs",
    )
    return {
        **{name: whole[name] for name in kept},
        "head": batch.head,
        "branches": [item.id for item in batch.branches],
        "queued": [item.id for item in batch.queued],
        "ejected": {item.id: f"{item.kind}: {item.reason}" for item in batch.ejections},
        "joined_files": sorted({item.file for item in batch.unions}),
        "flaky": sorted({item.test for item in batch.flaky}),
        "unisolated": list(batch.unisolated),
    }


_COMMANDS: dict[str, Callable[[argparse.Namespace, MergeTrain], Result]] = {
    "plan": _plan,
    "assemble": lambda args, train: _report(train.assemble(args.lane)),
    "resume": lambda args, train: _report(train.resume(args.number)),
    "status": _status,
    "approve": lambda args, train: _report(train.approve(args.number, args.by)),
    "reject": lambda args, train: _report(train.reject(args.number, args.reason, args.branches)),
}
