"""Command line of the collision check. Exit codes: 0 clean, 1 collision found, 2 something was not checked."""

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path

from astronous.common.errors import AstronousError, ConfigError
from astronous.common.files import exclusive_lock, read_json, read_yaml, write_json
from astronous.common.paths import home
from astronous.quality.collision.model import SEVERITIES, Branch, Report
from astronous.quality.collision.scan import scan
from astronous.quality.collision.settings import Settings, load_settings


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command and return its exit code."""
    options = _parser().parse_args(argv)
    try:
        settings = _with_options(load_settings(options.config), options)
        report = _scan_pair(options, settings) if options.command == "pair" else _scan_all(options, settings)
    except (AstronousError, OSError) as error:
        print(f"collision: {error}", file=sys.stderr)
        return 2
    print(
        json.dumps(report.to_dict(), ensure_ascii=False, indent=2)
        if options.json
        else _render(report, settings)
    )
    if report.at_least(settings.minimum_severity):
        return 1
    return 2 if report.unchecked else 0


def parse_branches(data: object) -> list[Branch]:
    """Read `{name: path}` or `{name: {path: ..., ref: ...}}`.

    Raises:
        ConfigError: An entry has no path, or the value is not a mapping.
    """
    if not isinstance(data, Mapping):
        raise ConfigError("the branch list must be a mapping of name to worktree path")
    branches = []
    for name, value in data.items():
        entry = value if isinstance(value, Mapping) else {"path": value}
        path, ref = entry.get("path"), entry.get("ref")
        if not isinstance(path, str) or not isinstance(ref, str | None):
            raise ConfigError(f"branch '{name}' needs a path, and a ref only as text")
        branches.append(Branch(str(name), Path(path).expanduser(), ref))
    return branches


def report_file() -> Path:
    """Return where `scan` keeps its last report."""
    return home() / "collision" / "last.json"


def _scan_all(options: argparse.Namespace, settings: Settings) -> Report:
    if not options.branches.is_file():
        raise ConfigError(
            f"{options.branches} does not exist; pass a YAML or JSON mapping of branch names to worktree paths"
        )
    branches = parse_branches(read_yaml(options.branches))
    # Each incremental scan builds on the last report, so two at once would drop what one of them found.
    with exclusive_lock(report_file().with_suffix(".lock")):
        previous = None
        if options.changed is not None and (stored := read_json(report_file())) is not None:
            previous = Report.from_dict(stored)
        changed = [name for name in (options.changed or "").split(",") if name] if previous else None
        report = scan(branches, settings, changed, previous)
        write_json(report_file(), report.to_dict())
    return report


def _scan_pair(options: argparse.Namespace, settings: Settings) -> Report:
    first, second = (options.name_a or options.path_a.name), (options.name_b or options.path_b.name)
    if first == second:
        raise ConfigError("both sides have the same name; pass --name-a and --name-b")
    branches = [Branch(first, options.path_a), Branch(second, options.path_b)]
    return scan(branches, replace(settings, compare_with_base=False))


def _with_options(settings: Settings, options: argparse.Namespace) -> Settings:
    return replace(
        settings,
        base_refs=(options.base,) if options.base else settings.base_refs,
        include_uncommitted=settings.include_uncommitted and not options.committed_only,
        minimum_severity=options.minimum_severity or settings.minimum_severity,
    )


def _render(report: Report, settings: Settings) -> str:
    lines = []
    for collision in report.at_least(settings.minimum_severity):
        lines.append(f"[{collision.severity}] {collision.kind}: {collision.summary}")
        lines += [
            f"    {side}: {text.splitlines()[0][:150]}" for side, text in collision.evidence.items() if text
        ]
    lines += [f"[not checked] {' and '.join(item.sides)}: {item.reason}" for item in report.unchecked]
    counts = ", ".join(
        f"{sum(item.severity == severity for item in report.collisions)} {severity}"
        for severity in reversed(SEVERITIES)
    )
    return "\n".join(
        [*lines, f"{len(report.branches)} branches checked; {counts}; {len(report.unchecked)} not checked"]
    )


def _parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--config", type=Path, help="settings file; default: $ASTRONOUS_HOME/config/collision.yaml"
    )
    common.add_argument("--base", help="base reference, instead of the configured ones")
    common.add_argument("--committed-only", action="store_true", help="ignore uncommitted edits")
    common.add_argument(
        "--minimum-severity", choices=SEVERITIES, help="lowest severity that fails the command"
    )
    common.add_argument("--json", action="store_true", help="print the whole report as JSON")

    parser = argparse.ArgumentParser(prog="collision", description="Warn when live branches collide.")
    commands = parser.add_subparsers(dest="command", required=True)
    every = commands.add_parser("scan", parents=[common], help="compare all live branches and the base")
    every.add_argument(
        "--branches", type=Path, required=True, help="YAML or JSON file: {name: worktree path}"
    )
    every.add_argument("--changed", help="names that moved since the last scan, separated by commas")
    pair = commands.add_parser("pair", parents=[common], help="compare two worktrees")
    pair.add_argument("path_a", type=Path)
    pair.add_argument("path_b", type=Path)
    pair.add_argument("--name-a")
    pair.add_argument("--name-b")
    return parser
