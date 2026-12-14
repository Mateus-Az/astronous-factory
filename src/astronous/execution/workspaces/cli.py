"""Command line of the pool.

Exit codes: 0 done, 1 the pool could not do it, 2 bad input or configuration, 3 a returned copy was kept.
"""

import argparse
import json
import sys
from collections.abc import Callable, Sequence
from dataclasses import asdict, replace
from pathlib import Path

from astronous.common.errors import AstronousError, ConfigError
from astronous.common.paths import config_path, home
from astronous.execution.workspaces.checkout import resolve
from astronous.execution.workspaces.commands import run_command
from astronous.execution.workspaces.model import Ports, Project, Request, Settings
from astronous.execution.workspaces.pool import Pool
from astronous.execution.workspaces.report import describe
from astronous.execution.workspaces.settings import load_settings

KEPT = 3


def main(arguments: Sequence[str]) -> int:
    options = _parser().parse_args(arguments)
    try:
        settings = load_settings(options.config or config_path("workspaces"))
        pool = Pool(options.root or home() / "workspaces", settings, Ports(run_command))
        command: Callable[[Pool, Settings, argparse.Namespace], int] = options.run
        return command(pool, settings, options)
    except AstronousError as error:
        print(f"workspaces: {error}", file=sys.stderr)
        return 2 if isinstance(error, ConfigError) else 1


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m astronous.execution.workspaces", description=__doc__)
    parser.add_argument("--config", type=Path, help="default: $ASTRONOUS_HOME/config/workspaces.yaml")
    parser.add_argument("--root", type=Path, help="default: $ASTRONOUS_HOME/workspaces")
    commands = parser.add_subparsers(required=True, metavar="command")

    warm = commands.add_parser("warm", help="prepare copies of the current base ahead of demand")
    warm.add_argument("project", nargs="*", help="default: every project")
    warm.set_defaults(run=_warm)

    lease = commands.add_parser("lease", help="take a copy and print its folder")
    lease.add_argument("project")
    lease.add_argument("--holder", required=True, help="who uses it; asking again returns the same copy")
    lease.add_argument("--commit", help="branch, tag or hash; default: the base")
    lease.add_argument("--json", action="store_true", help="print also the variables and read-only folders")
    lease.set_defaults(run=_lease)

    for name, run, about in (
        ("renew", _renew, "extend a lease"),
        ("release", _release, "return a copy; unpublished work keeps it on disk"),
        ("discard", _discard, "delete a holder's copy, or a kept one by id, with its work"),
    ):
        command = commands.add_parser(name, help=about)
        command.add_argument("holder")
        command.set_defaults(run=run)

    commands.add_parser("recover", help="clean up after a crash and ended leases").set_defaults(run=_recover)
    commands.add_parser("status", help="show copies, templates and the time saved").set_defaults(run=_status)
    return parser


def _warm(pool: Pool, settings: Settings, options: argparse.Namespace) -> int:
    failed = False
    for name in options.project or sorted(settings.projects):
        project = _project(settings, name)
        try:
            done = pool.warm(project, resolve(project.repository, project.base))
        except AstronousError as error:
            print(f"{name}: {error}", file=sys.stderr)
            failed = True
            continue
        if done.busy:
            print(f"{name}: another process is preparing it")
            continue
        missing = f", {done.missing} more did not fit in the limits" if done.missing else ""
        print(
            f"{name}: {'template built' if done.built else 'template is current'}, {done.ready} ready{missing}"
        )
    return int(failed)


def _lease(pool: Pool, settings: Settings, options: argparse.Namespace) -> int:
    project = _project(settings, options.project)
    commit = resolve(project.repository, options.commit or project.base)
    workspace = pool.lease(Request(project, commit, options.holder))
    if workspace.problem:
        print(f"workspaces: this copy is not prepared: {workspace.problem}", file=sys.stderr)
    print(json.dumps(asdict(workspace), default=str, indent=2) if options.json else workspace.path)
    return 0


def _renew(pool: Pool, _: Settings, options: argparse.Namespace) -> int:
    renewed = bool(pool.renew([options.holder]))
    print("renewed" if renewed else f"{options.holder} has no workspace")
    return int(not renewed)


def _release(pool: Pool, _: Settings, options: argparse.Namespace) -> int:
    returned = pool.release(options.holder)
    if not returned.kept:
        print("returned")
        return 0
    print(f"kept as {returned.id}: {returned.kept}")
    return KEPT


def _discard(pool: Pool, _: Settings, options: argparse.Namespace) -> int:
    found = pool.discard(options.holder)
    print("deleted" if found else f"nothing belongs to {options.holder}")
    return int(not found)


def _recover(pool: Pool, _: Settings, __: argparse.Namespace) -> int:
    done = pool.recover()
    print(f"removed {len(done.removed)}, kept {len(done.kept)} with unpublished work")
    return 0


def _status(pool: Pool, _: Settings, __: argparse.Namespace) -> int:
    print(describe(pool.store.copies(), pool.store.templates(), pool.savings.read()))
    return 0


def _project(settings: Settings, name: str) -> Project:
    if name not in settings.projects:
        known = ", ".join(sorted(settings.projects)) or "none; add one under `projects`"
        raise ConfigError(f"unknown project {name!r}; known: {known}")
    project = settings.projects[name]
    return replace(project, repository=project.repository.resolve())
