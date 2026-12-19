"""Command line for the state of requests. Prints JSON and exits with 0, or 1 when something was refused."""

import argparse
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any

from astronous.common.clock import system_clock
from astronous.common.errors import AstronousError, StateError
from astronous.common.paths import config_path, home
from astronous.engine.state.evidence import Evidence
from astronous.engine.state.executions import Failure
from astronous.engine.state.git import Proof, Repository
from astronous.engine.state.model import Branch, Execution
from astronous.engine.state.processes import is_process_alive, process_handle
from astronous.engine.state.settings import Settings, load_settings
from astronous.engine.state.store import RequestStore
from astronous.engine.state.tracker import NewRequest, Tracker
from astronous.engine.state.transitions import Order

Handler = Callable[[argparse.Namespace, Settings], Mapping[str, Any]]


def main(argv: Sequence[str] | None = None) -> int:
    options = _parser().parse_args(argv)
    try:
        answer = {"ok": True, **options.handler(options, load_settings(config_path("state")))}
    except (AstronousError, OSError) as error:
        answer = {"ok": False, "error": str(error)}
    print(json.dumps(answer, ensure_ascii=False, indent=2, default=_to_json))
    return 0 if answer["ok"] else 1


def read_evidence(path: Path) -> Evidence:
    try:
        # The time first: a file rewritten in between looks older than it is, and is refused instead of trusted.
        return Evidence(str(path), path.stat().st_mtime, path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as error:
        raise StateError(f"cannot read the evidence {path}: {error}") from error


def _tracker(settings: Settings) -> Tracker:
    return Tracker(settings, _store(), system_clock, is_process_alive)


def _store() -> RequestStore:
    return RequestStore(home() / "state" / "requests")


def _to_json(value: Any) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)
    raise TypeError(f"cannot print {type(value).__name__}")


def _create(options: argparse.Namespace, settings: Settings) -> Mapping[str, Any]:
    new = NewRequest(
        id=options.id,
        title=options.title,
        branch=options.branch,
        depends_on=tuple(options.depends_on),
        repository=options.repository,
        base_ref=options.base_ref,
    )
    return {"request": _tracker(settings).create(new)}


def _move(options: argparse.Namespace, settings: Settings) -> Mapping[str, Any]:
    evidence = tuple(read_evidence(path) for path in options.evidence)
    order = Order(options.to, options.reason, evidence)
    return {"request": _tracker(settings).move(options.id, order)}


def _start(options: argparse.Namespace, settings: Settings) -> Mapping[str, Any]:
    execution = Execution(
        options.role,
        handle=process_handle(options.pid),
        session=options.session,
        worktree=options.worktree,
    )
    return {"request": _tracker(settings).start(options.id, execution)}


def _finish(options: argparse.Namespace, settings: Settings) -> Mapping[str, Any]:
    return {"request": _tracker(settings).finish(options.id, options.role)}


def _fail(options: argparse.Namespace, settings: Settings) -> Mapping[str, Any]:
    return {"request": _tracker(settings).fail(options.id, Failure(options.role, options.reason))}


def _show(options: argparse.Namespace, _settings: Settings) -> Mapping[str, Any]:
    return {"request": _store().load(options.id)}


def _recover(_options: argparse.Namespace, settings: Settings) -> Mapping[str, Any]:
    return _listing(*_tracker(settings).recover())


def _reconcile(_options: argparse.Namespace, settings: Settings) -> Mapping[str, Any]:
    return _listing(*_tracker(settings).reconcile())


def _queue(_options: argparse.Namespace, settings: Settings) -> Mapping[str, Any]:
    return _listing(*_tracker(settings).queue())


def _check_merged(options: argparse.Namespace, settings: Settings) -> Mapping[str, Any]:
    """Check branches that have no request here, such as work tracked by another tool."""
    repository = Repository(Path(settings.repository).expanduser())
    tips = repository.tips(settings.base_ref)
    items = []
    for name in options.branch:
        commit = tips[name].commit if name in tips else ""
        proof: Proof = repository.prove(settings.base_ref, Branch(name, commit))
        items.append({"branch": name, "merged": proof.merged, "reason": proof.reason})
    return {"items": items}


def _listing(items: list[Any], problems: list[Any]) -> Mapping[str, Any]:
    return {"ok": not problems, "items": items, "problems": problems}


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="astronous-state", description=__doc__)
    commands = parser.add_subparsers(required=True, metavar="command")

    create = _command(commands, "create", _create, "store a new request in the first stage")
    create.add_argument("id")
    for name in ("--title", "--branch", "--repository", "--base-ref"):
        create.add_argument(name, default="")
    create.add_argument("--depends-on", nargs="+", default=[], metavar="ID")

    move = _command(commands, "move", _move, "move a request to another stage")
    move.add_argument("id")
    move.add_argument("to")
    move.add_argument("--evidence", nargs="+", default=[], type=Path, metavar="FILE")
    move.add_argument("--reason", default="")

    start = _command(commands, "start", _start, "record the local process that works in a role")
    _add_role(start)
    start.add_argument("pid", type=int)
    start.add_argument("--session", default="")
    start.add_argument("--worktree", default="")

    _add_role(_command(commands, "finish", _finish, "record that a role ended cleanly"))
    fail = _command(commands, "fail", _fail, "record a machine failure; counts no rework")
    _add_role(fail)
    fail.add_argument("--reason", default="")

    _command(commands, "show", _show, "print one request").add_argument("id")
    _command(commands, "recover", _recover, "after a crash, find executions whose process is gone")
    _command(commands, "reconcile", _reconcile, "bring every open request in line with Git")
    _command(commands, "queue", _queue, "reconcile, then list what waits and why")
    check = _command(commands, "check-merged", _check_merged, "tell whether branches are in the base")
    check.add_argument("branch", nargs="+")
    return parser


def _command(commands: Any, name: str, handler: Handler, summary: str) -> argparse.ArgumentParser:
    command: argparse.ArgumentParser = commands.add_parser(name, help=summary, description=summary)
    command.set_defaults(handler=handler)
    return command


def _add_role(command: argparse.ArgumentParser) -> None:
    command.add_argument("id")
    command.add_argument("role")
