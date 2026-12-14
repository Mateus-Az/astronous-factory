"""The command line: parse arguments, wire the pieces, print, and choose the exit code.

Exit codes: 0 approved, 1 rejected, 2 the tool could not run, 3 a stored verdict is stale.
"""

import argparse
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

from astronous.common import clock, files, paths
from astronous.common.errors import AstronousError, ConfigError
from astronous.quality.precheck.config import Config, load_config
from astronous.quality.precheck.model import Outcome, Request, Verdict
from astronous.quality.precheck.report import render_json, render_lines
from astronous.quality.precheck.runner import is_current, run

EXIT_CODES = {Outcome.APPROVED: 0, Outcome.REJECTED: 1, Outcome.ERROR: 2}
EXIT_STALE = 3


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="precheck", description="Fast static checks before a build.")
    parser.add_argument("worktree", help="folder of the git worktree to check")
    parser.add_argument("--base", help="ref to compare with; default: first existing configured candidate")
    parser.add_argument("--tests", help="tests the caller plans to run: a,b or @file with a YAML/JSON list")
    parser.add_argument("--full", action="store_true", help="check the whole tree, not only the change")
    parser.add_argument("--config", type=Path, help="configuration file; default: the user's precheck.yaml")
    parser.add_argument("--output", type=Path, help="where to store the verdict as JSON")
    parser.add_argument("--format", choices=("json", "lines"), default="json", help="what to print")
    parser.add_argument(
        "--verify", type=Path, metavar="VERDICT", help="stored verdict to compare with the worktree"
    )
    return parser


def parse_tests(raw: str | None) -> tuple[str, ...] | None:
    """Read the test selection: `a,b`, or `@path` to a YAML/JSON list (or a mapping with a `tests` list)."""
    if raw is None:
        return None
    if not raw.startswith("@"):
        return tuple(name for name in raw.split(",") if name)
    loaded = files.read_yaml(Path(raw[1:]))
    if loaded is None:
        raise ConfigError(f"{raw[1:]} does not exist or is empty; list the tests or drop --tests")
    names = loaded.get("tests", []) if isinstance(loaded, dict) else loaded
    if not isinstance(names, list):
        raise ConfigError(f"{raw[1:]} must hold a list of test names, or a mapping with a `tests` list")
    return tuple(str(name) for name in names)


def _load(args: argparse.Namespace, environ: Mapping[str, str]) -> Config:
    user_file = args.config
    if user_file is None and paths.config_path("precheck", environ).is_file():
        user_file = paths.config_path("precheck", environ)
    return load_config(user_file)


def _store(verdict: Verdict, args: argparse.Namespace, environ: Mapping[str, str]) -> None:
    name = Path(args.worktree).resolve().name
    target = args.output or paths.home(environ) / "precheck" / f"{name}.json"
    files.write_json(target, verdict.to_dict())


def _verify(args: argparse.Namespace, config: Config) -> int:
    stored = files.read_json(args.verify)
    if not isinstance(stored, dict):
        raise ConfigError(f"{args.verify} does not exist or is not a stored verdict; run the precheck first")
    current = is_current(stored, Path(args.worktree), config)
    print("current" if current else "stale: the tree changed since the verdict; run the precheck again")
    return 0 if current else EXIT_STALE


def main(argv: Sequence[str] | None = None, environ: Mapping[str, str] = os.environ) -> int:
    args = build_parser().parse_args(argv)
    try:
        config = _load(args, environ)
        if args.verify:
            return _verify(args, config)
        verdict = run(
            Request(args.worktree, args.base, parse_tests(args.tests), args.full), config, clock.system_clock
        )
        _store(verdict, args, environ)
    except (AstronousError, OSError) as error:
        print(f"precheck: {error}", file=sys.stderr)
        return EXIT_CODES[Outcome.ERROR]
    print(render_json(verdict) if args.format == "json" else render_lines(verdict))
    return EXIT_CODES[verdict.outcome]
