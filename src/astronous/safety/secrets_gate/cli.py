"""Command line of the secrets gate: wires settings, waivers and the clock, runs one scan, prints one JSON report.

Exit status: 0 clean, 1 blocked, 2 bad usage or configuration. A value found is never printed.
"""

import argparse
import io
import json
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, BinaryIO

from astronous.common.clock import Clock, system_clock
from astronous.common.errors import AstronousError, ConfigError
from astronous.common.files import decode_written, write_text
from astronous.common.paths import config_path, home
from astronous.safety.secrets_gate import runner
from astronous.safety.secrets_gate.gate import Gate
from astronous.safety.secrets_gate.model import Report
from astronous.safety.secrets_gate.settings import Settings, load_settings
from astronous.safety.secrets_gate.waivers import add_waiver, load_waivers


@dataclass(frozen=True)
class Streams:
    stdin: BinaryIO
    stdout: BinaryIO


Handler = Callable[[argparse.Namespace, Gate, Settings, Streams], int]


def main(
    argv: Sequence[str] | None = None,
    *,
    stdin: BinaryIO | None = None,
    stdout: BinaryIO | None = None,
    clock: Clock = system_clock,
) -> int:
    """Run one command and return the exit status."""
    args = _parser().parse_args(argv)
    streams = Streams(stdin or sys.stdin.buffer, stdout or sys.stdout.buffer)
    try:
        settings = load_settings(args.config or config_path("secrets_gate"))
        today = datetime.fromtimestamp(clock(), UTC).date()
        waivers_path = args.waivers or home() / "secrets_gate" / "waivers.yaml"
        if args.command == "waivers":
            return _waivers(args, waivers_path, settings, today, streams.stdout)
        gate = Gate(settings, load_waivers(waivers_path, today, settings.waiver_max_days), today)
        return HANDLERS[args.command](args, gate, settings, streams)
    except (AstronousError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


def _scan_diff(args: argparse.Namespace, gate: Gate, settings: Settings, streams: Streams) -> int:
    return _emit(runner.check_diff(gate, args.worktree, args.base or settings.base_ref), args, streams)


def _scan_history(args: argparse.Namespace, gate: Gate, settings: Settings, streams: Streams) -> int:
    return _emit(runner.check_history(gate, args.worktree, args.base or settings.base_ref), args, streams)


def _scan_patch(args: argparse.Namespace, gate: Gate, _: Settings, streams: Streams) -> int:
    raw = streams.stdin.read() if args.patch == "-" else args.patch.read_bytes()
    return _emit(gate.check_patch(decode_written(raw, "replace")), args, streams)


def _scan_repo(args: argparse.Namespace, gate: Gate, _: Settings, streams: Streams) -> int:
    return _emit(runner.check_repo(gate, args.root), args, streams)


def _scan_folder(args: argparse.Namespace, gate: Gate, _: Settings, streams: Streams) -> int:
    return _emit(runner.check_folder(gate, args.root), args, streams)


def _scan_log(args: argparse.Namespace, gate: Gate, _: Settings, streams: Streams) -> int:
    if args.source == "-":
        source = io.TextIOWrapper(streams.stdin, "utf-8", "surrogateescape", newline="")
        return _emit(runner.check_log(gate, source, runner.STDIN_LABEL, args.clean_output), args, streams)
    if args.clean_output and args.clean_output.exists() and args.clean_output.samefile(args.source):
        raise ConfigError("--clean-output is the log itself; write the masked copy to another file")
    with runner.open_log(Path(args.source)) as file:
        return _emit(runner.check_log(gate, file, args.source, args.clean_output), args, streams)


def _mask(args: argparse.Namespace, gate: Gate, _: Settings, streams: Streams) -> int:
    extra = decode_written(args.values_file.read_bytes()).splitlines() if args.values_file else []
    text = streams.stdin.read().decode("utf-8", "surrogateescape")
    streams.stdout.write(gate.mask_text(text, extra).text.encode("utf-8", "surrogateescape"))
    return 0


def _waivers(args: argparse.Namespace, path: Path, settings: Settings, today: date, out: BinaryIO) -> int:
    if args.action == "add":
        raw = {
            key: getattr(args, key) for key in ("path", "fingerprint", "reason", "owner", "expires", "rule")
        }
        record: Any = add_waiver(
            path, {k: v for k, v in raw.items() if v}, today, settings.waiver_max_days
        ).to_dict()
    else:
        record = [item.to_dict() for item in load_waivers(path, today, settings.waiver_max_days)]
    out.write((json.dumps(record, indent=2) + "\n").encode("utf-8"))
    return 0


def _emit(report: Report, args: argparse.Namespace, streams: Streams) -> int:
    text = json.dumps(report.to_dict(), indent=2) + "\n"
    if args.output:
        write_text(args.output, text)
    streams.stdout.write(text.encode("utf-8"))
    return 0 if report.passed else 1


HANDLERS: dict[str, Handler] = {
    "diff": _scan_diff,
    "history": _scan_history,
    "patch": _scan_patch,
    "repo": _scan_repo,
    "folder": _scan_folder,
    "log": _scan_log,
    "mask": _mask,
}


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="secrets_gate", description=__doc__)
    parser.add_argument(
        "--config", type=Path, help="settings file; default: the user's secrets_gate.yaml, if any"
    )
    parser.add_argument(
        "--waivers", type=Path, help="waiver file; default: $ASTRONOUS_HOME/secrets_gate/waivers.yaml"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for name, text in (
        ("diff", "what the branch adds over the base"),
        ("history", "every commit over the base"),
    ):
        command = _scan_command(commands, name, text)
        command.add_argument("worktree", type=Path)
        command.add_argument("--base", help="base ref; default: base_ref of the settings")
    _scan_command(commands, "patch", "a unified diff from a file or `-`").add_argument(
        "patch", type=_file_or_stdin
    )
    for name, text in (("repo", "files Git tracks"), ("folder", "every file under a folder")):
        _scan_command(commands, name, text).add_argument("root", type=Path)
    log = _scan_command(commands, "log", "a log file or `-`, line by line")
    log.add_argument("source")
    log.add_argument("--clean-output", type=Path, help="write a masked copy here; the original is untouched")
    mask = commands.add_parser("mask", help="mask standard input and write it to standard output")
    mask.add_argument("--values-file", type=Path, help="file with one literal value per line to mask as well")
    waivers = commands.add_parser("waivers", help="list or add waivers")
    waivers.add_argument("action", choices=("list", "add"))
    for key in ("path", "fingerprint", "reason", "owner", "expires", "rule"):
        waivers.add_argument(f"--{key}")
    return parser


def _scan_command(commands: Any, name: str, text: str) -> argparse.ArgumentParser:
    command: argparse.ArgumentParser = commands.add_parser(name, help=f"scan {text}")
    command.add_argument("--output", type=Path, help="also write the JSON report to this file")
    return command


def _file_or_stdin(value: str) -> Path | str:
    return value if value == "-" else Path(value)
