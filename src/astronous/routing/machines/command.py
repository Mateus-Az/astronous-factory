"""Command line of the machine router: parses arguments, prints JSON. Every rule lives in the other modules."""

import argparse
import json
import sys
from collections.abc import Callable, Sequence
from dataclasses import asdict, fields
from pathlib import Path
from typing import Any, get_args

from astronous.common.errors import AstronousError
from astronous.common.paths import config_path, home
from astronous.routing.machines.model import ReservationRequest, Sample, State, WorkRequest
from astronous.routing.machines.records import Record, build
from astronous.routing.machines.router import MachineRouter
from astronous.routing.machines.settings import load_catalog, load_samples

Result = tuple[bool, dict[str, Any]]


def main(argv: Sequence[str] | None = None) -> int:
    """Run one command. Return 0 for yes, 1 for a valid "no" (its reason is in the JSON), 2 for an error."""
    options = _parser().parse_args(argv)
    run: Callable[[MachineRouter, argparse.Namespace], Result] = options.run
    try:
        ok, result = run(MachineRouter(options.root, load_catalog(options.config)), options)
    except (AstronousError, OSError) as error:
        print(f"machines: {error}", file=sys.stderr)
        return 2
    print(json.dumps({"ok": ok, **result}, ensure_ascii=False, indent=2))
    return 0 if ok else 1


def _choose(router: MachineRouter, options: argparse.Namespace) -> Result:
    request = _request(WorkRequest, options)
    choice = router.choose(request, _samples(options))
    return choice.machine_id is not None, asdict(choice)


def _reserve(router: MachineRouter, options: argparse.Namespace) -> Result:
    reservation = router.reserve(_request(ReservationRequest, options))
    if reservation is None:
        return False, {"reason": f"no free slot on {options.machine_id}"}
    return True, asdict(reservation)


def _release(router: MachineRouter, options: argparse.Namespace) -> Result:
    return True, {"released": router.release(options.reservation)}


def _set_state(router: MachineRouter, options: argparse.Namespace) -> Result:
    return True, asdict(router.set_state(options.machine, options.state, options.reason))


def _record_probe(router: MachineRouter, options: argparse.Namespace) -> Result:
    return True, asdict(router.record_probe(options.machine, options.outcome == "ok"))


def _record_samples(router: MachineRouter, options: argparse.Namespace) -> Result:
    activity = router.record_samples(_samples(options))
    return True, {"machines": {name: asdict(item) for name, item in activity.items()}}


def _idle(router: MachineRouter, options: argparse.Namespace) -> Result:
    queue = dict(options.queued) if options.queued else None
    return True, asdict(router.idle_report(_samples(options), queue))


def _diagnose(router: MachineRouter, options: argparse.Namespace) -> Result:
    health = router.diagnose(_samples(options))
    machines = [{**asdict(item), "status": item.status} for item in health]
    return not any(item.failures for item in health), {"machines": machines}


def _request(record: type[Record], options: argparse.Namespace) -> Record:
    """Build a request from the arguments named like its fields."""
    return build(record, {item.name: getattr(options, item.name) for item in fields(record)}, record.__name__)


def _samples(options: argparse.Namespace) -> dict[str, Sample]:
    return load_samples(options.samples or options.root / "samples.json")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="machines", description="Choose and watch the machines that run work."
    )
    parser.add_argument("--config", type=Path, default=config_path("machines"), help="machine catalog")
    parser.add_argument(
        "--root", type=Path, default=home() / "machines", help="directory of the stored state"
    )
    parser.add_argument("--samples", type=Path, help="machine readings; default <root>/samples.json")
    commands = parser.add_subparsers(required=True, metavar="command")
    _add_choose(commands)
    _add_reserve(commands)
    _add(commands, "release", _release, "give a slot back").add_argument("reservation")
    _add_state_commands(commands)
    _add(commands, "record-samples", _record_samples, "advance the idle count; run every few minutes")
    idle = _add(commands, "idle", _idle, "list paid machines standing idle")
    idle.add_argument("--queued", type=_work_count, action="append", metavar="WORK=COUNT")
    _add(commands, "diagnose", _diagnose, "list what keeps machines from working")
    return parser


def _add_choose(commands: Any) -> None:
    choose = _add(commands, "choose", _choose, "pick a machine for a kind of work")
    choose.add_argument("work")
    choose.add_argument("--pinned", metavar="MACHINE", help="this machine or none")
    choose.add_argument("--urgent", action="store_true", help="may use urgent slots")
    choose.add_argument("--reference-environment-only", action="store_true")
    choose.add_argument("--free-disk-gb", type=float, default=0)
    choose.add_argument("--free-gpu-memory-gb", type=float, default=0)


def _add_reserve(commands: Any) -> None:
    reserve = _add(commands, "reserve", _reserve, "take a slot with an owner and a deadline")
    reserve.add_argument("machine_id", metavar="machine")
    reserve.add_argument("work")
    reserve.add_argument("--owner", required=True)
    reserve.add_argument("--pid", type=int, required=True)
    reserve.add_argument("--process-started-at", type=float, required=True, metavar="EPOCH")
    reserve.add_argument("--seconds", type=float, default=ReservationRequest.seconds)
    reserve.add_argument("--urgent", action="store_true")


def _add_state_commands(commands: Any) -> None:
    state = _add(commands, "set-state", _set_state, "mark a machine ready, preparing or out")
    state.add_argument("machine")
    state.add_argument("state", choices=get_args(State))
    state.add_argument("--reason", default="")
    probe = _add(commands, "record-probe", _record_probe, "record whether a machine answered")
    probe.add_argument("machine")
    probe.add_argument("outcome", choices=("ok", "failed"))


def _add(commands: Any, name: str, run: Callable[..., Result], summary: str) -> argparse.ArgumentParser:
    command: argparse.ArgumentParser = commands.add_parser(name, help=summary, description=summary)
    command.set_defaults(run=run)
    return command


def _work_count(text: str) -> tuple[str, int]:
    work, _, count = text.partition("=")
    if not work or not count.isdecimal():
        raise argparse.ArgumentTypeError(f"{text!r} is not WORK=COUNT")
    return work, int(count)
