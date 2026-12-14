"""Command line: `plan` lists the captures of a batch, `check` judges the captures that were taken.

This is the one place that wires files, environment and output together.
Exit codes of `check`: 0 pass, 1 fail, 2 data missing (capture again, do not blame the change), 3 bad configuration.
"""

import argparse
import json
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from pathlib import Path

from astronous.common import files, paths
from astronous.common.errors import AstronousError
from astronous.quality.visual_check import evaluate, facts, plan, report
from astronous.quality.visual_check.catalog import Catalog, load_catalog, require_folder_name

CONFIG_ERROR = 3


def main(argv: Sequence[str] | None = None, environ: Mapping[str, str] = os.environ) -> int:
    arguments = _parser().parse_args(argv)
    try:
        catalog = load_catalog(_catalog_path(arguments.catalog, environ))
        require_folder_name(arguments.batch, "batch name")
        if arguments.command == "plan":
            return _run_plan(arguments, catalog)
        return _run_check(arguments, catalog, environ)
    except AstronousError as error:
        print(f"visual_check: {error}", file=sys.stderr)
        return CONFIG_ERROR


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="visual_check", description="Check evidence frames of a batch.")
    commands = parser.add_subparsers(dest="command", required=True)
    planner = commands.add_parser("plan", help="list the captures to take")
    checker = commands.add_parser("check", help="judge the captures that were taken")
    for command in (planner, checker):
        command.add_argument("--batch", required=True, help="name of the batch; one folder name")
        command.add_argument(
            "--catalog",
            type=Path,
            help="catalog file; default: the user configuration, then the packaged one",
        )
    planner.add_argument(
        "--all-on-file", type=Path, help="KEY=VALUE file that switches every optional feature on"
    )
    planner.add_argument("--out", type=Path, help="write the plan here instead of printing it")
    checker.add_argument("--captures", type=Path, required=True, help="folder with one sub-folder per scene")
    checker.add_argument(
        "--reference", type=Path, help="folder with the same layout from the last accepted batch"
    )
    checker.add_argument(
        "--commit",
        type=_commit,
        action="append",
        default=[],
        metavar="REQUEST=HASH",
        help="a request of the batch and its commit, so that the result is evidence for it; repeat for each",
    )
    checker.add_argument("--out", type=Path, help="folder for the JSON and text results")
    return parser


def _commit(text: str) -> tuple[str, str]:
    request, separator, commit = text.rpartition("=")
    if not (separator and request and commit):
        raise argparse.ArgumentTypeError(f"expected REQUEST=HASH, not {text!r}")
    return request, commit


def _catalog_path(given: Path | None, environ: Mapping[str, str]) -> Path | None:
    if given is not None:
        return given
    configured = paths.config_path("visual_check", environ)
    return configured if configured.is_file() else None


def _run_plan(arguments: argparse.Namespace, catalog: Catalog) -> int:
    all_on_file = arguments.all_on_file or (Path(catalog.all_on_file) if catalog.all_on_file else None)
    all_on = plan.read_settings_file(all_on_file, catalog.settings_prefix) if all_on_file else None
    text = json.dumps(asdict(plan.plan(catalog, arguments.batch, all_on)), indent=2, sort_keys=True) + "\n"
    if arguments.out:
        files.write_text(arguments.out, text)
    else:
        print(text, end="")
    return 0


def _run_check(arguments: argparse.Namespace, catalog: Catalog, environ: Mapping[str, str]) -> int:
    collected = facts.read_facts(catalog, arguments.captures, arguments.reference)
    result = evaluate.evaluate(catalog, arguments.batch, collected)
    folder = arguments.out or paths.home(environ) / "visual_check" / arguments.batch
    files.write_json(folder / "visual_check.json", report.to_dict(result, dict(arguments.commit)))
    text = report.to_markdown(result)
    files.write_text(folder / "visual_check.md", text)
    print(text, end="")
    return result.exit_code
