"""Command line of output_digest: read the flags, run the command or read the pipe, print, return the exit code."""

import argparse
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, BinaryIO

from astronous.common import files
from astronous.common.errors import AstronousError
from astronous.observability.output_digest.command import run_command
from astronous.observability.output_digest.model import Digest, Request
from astronous.observability.output_digest.service import Runtime, digest
from astronous.observability.output_digest.settings import load_settings

EXIT_USAGE = 2
_LIMIT_FLAGS = ("max_bytes", "max_lines", "head_lines", "tail_lines", "max_errors")


def main(
    argv: Sequence[str] | None = None, environ: Mapping[str, str] = os.environ, stdin: BinaryIO | None = None
) -> int:
    """Shorten the output of a command, or of a pipe with `--stdin`.

    Returns the exit code of the command; with `--stdin`, the value of `--exit-code`. Exit 2 means bad input or a
    configuration that cannot be read.
    """
    parser = _parser()
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command and not args.stdin and (stdin is None and sys.stdin.isatty()):
        parser.error("give a command to run, or use --stdin to read a pipe")
    try:
        settings = load_settings(environ, _overrides(args))
        runtime = Runtime(environ=environ)
        output, exit_code = _collect(command, args, stdin)
        result = digest(output, _request(args, exit_code), settings, runtime)
        result = _write_result(args.json_output, result)
    except AstronousError as error:
        print(f"output_digest: {error}", file=sys.stderr)
        return EXIT_USAGE
    _show(result)
    return exit_code


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="output_digest",
        usage="output_digest [options] [--] [command ...]",
        description="Shorten long output; never hide an error.",
    )
    parser.add_argument("--stdin", action="store_true", help="read the output from the standard input")
    parser.add_argument(
        "--exit-code", type=int, default=0, help="exit code of the producer, with --stdin (default 0)"
    )
    parser.add_argument("--label", default="cmd", help="name used in the file name of the full output")
    parser.add_argument(
        "--scope",
        default="",
        help="folder name that groups related outputs; also the task when the environment has none",
    )
    parser.add_argument("--log-dir", help="root of the full outputs and the index")
    parser.add_argument("--log-file", help="write the full output here, even when it is short")
    parser.add_argument("--raw", action="store_true", help="print everything and write nothing")
    parser.add_argument("--json-output", help="write the result record to this file")
    for name in _LIMIT_FLAGS:
        parser.add_argument("--" + name.replace("_", "-"), type=int, dest=name, help=f"override `{name}`")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    return parser


def _overrides(args: argparse.Namespace) -> dict[str, Any]:
    return {name: getattr(args, name) for name in _LIMIT_FLAGS if getattr(args, name) is not None}


def _request(args: argparse.Namespace, exit_code: int) -> Request:
    return Request(
        exit_code=exit_code,
        label=args.label,
        scope=args.scope,
        log_dir=Path(args.log_dir) if args.log_dir else None,
        log_file=Path(args.log_file) if args.log_file else None,
        raw=args.raw,
    )


def _collect(command: Sequence[str], args: argparse.Namespace, stdin: BinaryIO | None) -> tuple[bytes, int]:
    if command and not args.stdin:
        if args.label == "cmd":
            args.label = Path(command[0]).name
        completed = run_command(command)
        return completed.output, completed.exit_code
    return (stdin or sys.stdin.buffer).read(), args.exit_code


def _write_result(target: str | None, result: Digest) -> Digest:
    """Write the result record; a failure becomes a warning, because the output of the command must still be shown."""
    if not target:
        return result
    try:
        files.write_json(Path(target), result.to_dict())
    except OSError as error:
        return replace(result, warnings=(*result.warnings, f"could not write {target} ({error})"))
    return result


def _show(result: Digest) -> None:
    for warning in result.warnings:
        print(f"output_digest: {warning}", file=sys.stderr)
    sys.stdout.write(result.text + ("\n" if result.shortened else ""))
    sys.stdout.flush()
