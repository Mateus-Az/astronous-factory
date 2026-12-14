"""Command line of the mutation check: read settings, run, write the report, choose the exit code."""

import argparse
import json
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from astronous.common import files, paths
from astronous.common.errors import AstronousError, ConfigError
from astronous.quality.mutation import runner
from astronous.quality.mutation.config import MutationConfig, build_config, merge_settings
from astronous.quality.mutation.report import Report

DEFAULTS_FILE = Path(__file__).with_name("defaults.yaml")
EXIT_OK, EXIT_SURVIVED, EXIT_USAGE = 0, 1, 2

_FLAGS = {
    "worktree": str,
    "base_ref": str,
    "command": str,
    "mode": str,
    "max_mutations": int,
    "time_limit_s": float,
    "base_time_limit_s": float,
    "max_target_sources": int,
    "state_dir": str,
    "run_id": str,
    "output_json": str,
    "output_md": str,
}


def main(argv: Sequence[str] | None = None, environ: Mapping[str, str] = os.environ) -> int:
    """Run the check. Exit 0 when done or skipped, 1 in `require` mode when a mutation survived, 2 on bad input."""
    try:
        config = build_config(_settings(_parser().parse_args(argv), environ), environ)
        report = runner.run(config, environ)
        _write_outputs(config, report)
    except AstronousError as error:
        print(f"mutation: {error}", file=sys.stderr)
        return EXIT_USAGE
    print(json.dumps(report.to_dict(), ensure_ascii=False))
    return _exit_code(config, report)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mutation", description="Break the lines a change added and require the tests to notice."
    )
    parser.add_argument("--input", help="YAML or JSON file with any of the settings below")
    for name, kind in _FLAGS.items():
        parser.add_argument("--" + name.replace("_", "-"), dest=name, type=kind)
    parser.add_argument("--target", dest="targets", action="append", help="test target name; repeatable")
    parser.add_argument("--list-only", action="store_true", default=None, help="list mutations, run nothing")
    return parser


def _settings(args: argparse.Namespace, environ: Mapping[str, str]) -> dict[str, Any]:
    if args.input and not Path(args.input).is_file():
        raise ConfigError(f"{args.input} does not exist; pass a YAML or JSON settings file with --input")
    layers = [
        _mapping(files.read_yaml(DEFAULTS_FILE), DEFAULTS_FILE),
        _mapping(
            files.read_yaml(paths.config_path("mutation", environ)), paths.config_path("mutation", environ)
        ),
        _mapping(files.read_yaml(Path(args.input)), Path(args.input)) if args.input else {},
        {key: value for key, value in vars(args).items() if key != "input" and value is not None},
    ]
    return merge_settings(*layers)


def _mapping(value: Any, source: Path) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ConfigError(f"{source} must hold a mapping of settings, not {type(value).__name__}")
    return value


def _write_outputs(config: MutationConfig, report: Report) -> None:
    default = config.state_dir / _plain_name(f"{runner.run_id(config)}.json")
    files.write_json(config.output_json or default, report.to_dict())
    if config.output_md:
        files.write_text(config.output_md, report.to_markdown())


def _plain_name(name: str) -> str:
    """A file name that cannot leave its folder: anything but letters, digits, dot, dash and underscore becomes `_`."""
    return "".join(char if char.isalnum() or char in "._-" else "_" for char in name)


def _exit_code(config: MutationConfig, report: Report) -> int:
    if report.verdict == "error":
        return EXIT_USAGE
    if config.mode == "require" and report.count("survived"):
        return EXIT_SURVIVED
    return EXIT_OK
