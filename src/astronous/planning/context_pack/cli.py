"""Command line: `build`, `status` and `delta`. Parses arguments and wires the real clock, git and paths."""

import argparse
import json
import os
import sys
import time
from collections.abc import Mapping, Sequence
from pathlib import Path

from astronous.common.errors import AstronousError
from astronous.common.paths import config_path, home
from astronous.planning.context_pack.model import MODES
from astronous.planning.context_pack.service import PackRequest, build_pack, pack_delta, pack_status
from astronous.planning.context_pack.settings import load_settings
from astronous.planning.context_pack.sources import Runtime, run_git


def main(argv: Sequence[str] | None = None, environ: Mapping[str, str] = os.environ) -> int:
    """Run the command. Returns 0 on success, 1 for a usage or configuration problem, 2 for a disk error."""
    args = _parser().parse_args(argv)
    try:
        settings = load_settings(config_path("context_pack", environ))
        runtime = Runtime(home(environ), Path.home(), time.time(), run_git)
        if args.command == "build":
            _print_build(build_pack(_request(args), settings, runtime), args.json)
        elif args.command == "status":
            _print_status(pack_status(args.task_id, settings, runtime), args.json)
        else:
            print("\n".join(pack_delta(args.task_id, settings, runtime)))
    except AstronousError as error:
        print(f"context_pack: {error}", file=sys.stderr)
        return 1
    except OSError as error:
        print(f"context_pack: disk error: {error}", file=sys.stderr)
        return 2
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="context-pack", description="Build the context an agent receives, within a size limit."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("build", help="write the pack for a task")
    build.add_argument("--mode", choices=MODES, default="build")
    build.add_argument("--budget-bytes", type=int)
    build.add_argument("--budget-tokens", type=int)
    build.add_argument("--environment", help="machine or environment name, to select lessons")
    build.add_argument(
        "--neutralize-slash", action="store_true", help="stop a lone /word from running as a client command"
    )
    build.add_argument("--mask-paths", action="store_true", help="replace private path prefixes by labels")
    build.add_argument(
        "--input", help="YAML or JSON file with the task and sources, instead of discovering them"
    )
    status = commands.add_parser("status", help="say whether the stored pack is still current")
    delta = commands.add_parser("delta", help="print only what is new since the pack or the last delta")
    for command in (build, status, delta):
        command.add_argument("task_id")
    for command in (build, status):
        command.add_argument("--json", action="store_true")
    return parser


def _request(args: argparse.Namespace) -> PackRequest:
    return PackRequest(
        args.task_id, args.mode, args.budget_bytes, args.budget_tokens, args.environment,
        args.neutralize_slash, args.mask_paths, args.input,
    )  # fmt: skip


def _print_build(manifest: Mapping[str, object], as_json: bool) -> None:
    if as_json:
        print(json.dumps(manifest, ensure_ascii=False, indent=2))
        return
    omitted, warnings = len(manifest["omitted"]), len(manifest["warnings"])  # type: ignore[arg-type]
    print(
        f"{manifest['id']}: {manifest['total_bytes']}/{manifest['budget_bytes']} B, {omitted} omitted, {warnings} warnings"
    )


def _print_status(status: Mapping[str, object], as_json: bool) -> None:
    if as_json:
        print(json.dumps(status, ensure_ascii=False))
    else:
        print("fresh" if status["fresh"] else "STALE: " + "; ".join(status["reasons"]))  # type: ignore[arg-type]
