"""The `lessons` command line. Parses arguments, calls a use case, prints; holds no rule of its own."""

import argparse
import json
import sys
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, TextIO

import yaml

from astronous.common import paths
from astronous.common.clock import Clock, system_clock
from astronous.common.errors import AstronousError
from astronous.knowledge.lessons import service
from astronous.knowledge.lessons.ledger import Update
from astronous.knowledge.lessons.model import LessonError
from astronous.knowledge.lessons.search import Query, reaches_a_job
from astronous.knowledge.lessons.settings import Settings, load_settings
from astronous.knowledge.lessons.store import Store

_DESCRIPTION = """Lessons from past failures.
  register [--file F]            add a lesson or one more occurrence (JSON or YAML in a file or on stdin)
  replace OLD_ID [--file F]      create the new lesson and retire the old one
  search --files a,b --topics t  the block to paste in a request; --job J remembers what J received
  extract RECORDS...             propose lessons from JSON-lines failure records
  mark ID active|promoted|archived|ignored
  outcome JOB --passed|--failed  [--repeated ID,ID]
  audit [--repo DIR]             what to promote, triage, rewrite or retire
  list [--state S]
Every command takes --store DIR, --config FILE and --json."""


@dataclass(frozen=True)
class Context:
    """What every command needs, wired once in `main`."""

    store: Store
    settings: Settings
    now: float
    stdin: TextIO


Result = tuple[Any, str]
"""What a command returns: the data for `--json` and the text for people."""


def main(argv: Sequence[str] | None = None, clock: Clock = system_clock, stdin: TextIO | None = None) -> int:
    """Run the command. Returns 0 on success and 1 when a lesson is refused or the store cannot be read."""
    args = _parser().parse_args(argv)
    try:
        context = Context(
            store=Store(args.store or paths.home() / "lessons"),
            settings=load_settings(args.config or _default_config()),
            now=clock(),
            stdin=stdin or sys.stdin,
        )
        payload, text = _COMMANDS[args.command](args, context)
    except AstronousError as error:
        print(f"lessons: {error}", file=sys.stderr)
        return 1
    print(json.dumps(payload, ensure_ascii=False, indent=2) if args.json else text)
    return 0


def _default_config() -> Path | None:
    path = paths.config_path("lessons")
    return path if path.exists() else None


def _parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--store", type=Path, help="data directory (default: $ASTRONOUS_HOME/lessons)")
    common.add_argument(
        "--config", type=Path, help="options file (default: $ASTRONOUS_HOME/config/lessons.yaml)"
    )
    common.add_argument("--json", action="store_true")
    parser = argparse.ArgumentParser(
        prog="lessons", description=_DESCRIPTION, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("register", "replace", "search", "extract", "mark", "outcome", "audit", "list"):
        commands.add_parser(name, parents=[common])
    _add_arguments(commands.choices)
    return parser


def _add_arguments(commands: dict[str, argparse.ArgumentParser]) -> None:
    for name in ("register", "replace"):
        commands[name].add_argument("--file", type=Path)
    commands["replace"].add_argument("old_id")
    search = commands["search"]
    search.add_argument("--files", default="")
    search.add_argument("--topics", default="")
    search.add_argument("--environment")
    search.add_argument("--limit", type=int)
    search.add_argument("--max-chars", type=int)
    search.add_argument("--include-hidden", action="store_true")
    search.add_argument("--job")
    commands["extract"].add_argument("sources", nargs="+", type=Path)
    commands["mark"].add_argument("id")
    commands["mark"].add_argument("state")
    commands["mark"].add_argument("--ref")
    commands["mark"].add_argument("--note")
    outcome = commands["outcome"]
    outcome.add_argument("job_id")
    verdict = outcome.add_mutually_exclusive_group(required=True)
    verdict.add_argument("--passed", action="store_true")
    verdict.add_argument("--failed", action="store_true")
    outcome.add_argument("--repeated", default="")
    commands["audit"].add_argument("--repo", type=Path)
    commands["list"].add_argument("--state")


def _read_raw(args: argparse.Namespace, stdin: TextIO) -> dict[str, Any]:
    try:
        text = args.file.read_text(encoding="utf-8") if args.file else stdin.read()
        data = yaml.safe_load(text)
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as error:
        raise LessonError(f"the lesson cannot be read as JSON or YAML: {error}") from error
    if not isinstance(data, dict):
        raise LessonError("the input must be one JSON or YAML mapping with the lesson fields")
    return data


_NO_MATCH = (
    "no job will receive it: give it a file, or a topic or environment naming a profile, role or machine"
)


def _announce(update: Update) -> Result:
    """Say what changed, and warn when the lesson cannot reach any job."""
    payload: dict[str, Any] = {"outcome": update.outcome, "id": update.lesson_id}
    text = f"{update.outcome} {update.lesson_id}"
    lesson = next(item for item in update.lessons if item.id == update.lesson_id)
    if not reaches_a_job(lesson):
        payload["warning"] = _NO_MATCH
        text = f"{text}\nwarning: {_NO_MATCH}"
    return payload, text


def _register(args: argparse.Namespace, ctx: Context) -> Result:
    return _announce(service.register(ctx.store, _read_raw(args, ctx.stdin), ctx.settings, ctx.now))


def _replace(args: argparse.Namespace, ctx: Context) -> Result:
    raw = _read_raw(args, ctx.stdin)
    return _announce(service.replace(ctx.store, args.old_id, raw, ctx.settings, ctx.now))


def _search(args: argparse.Namespace, ctx: Context) -> Result:
    limits = ctx.settings.search
    query = Query(
        files=tuple(_split(args.files)),
        topics=tuple(_split(args.topics, spaces=True)),
        environment=args.environment,
        limit=args.limit or limits.limit,
        max_chars=args.max_chars or limits.max_chars,
        include_hidden=args.include_hidden,
    )
    result = service.find(ctx.store, query, ctx.settings, ctx.now, args.job)
    return asdict(result), result.prompt_block


def _extract(args: argparse.Namespace, ctx: Context) -> Result:
    report = asdict(service.extract(ctx.store, args.sources, ctx.settings, ctx.now))
    return report, " ".join(f"{key}={value}" for key, value in report.items())


def _mark(args: argparse.Namespace, ctx: Context) -> Result:
    update = service.mark(ctx.store, args.id, args.state, ctx.now, args.ref, args.note)
    return {"id": update.lesson_id, "state": args.state}, f"{update.lesson_id} is now {args.state}"


def _outcome(args: argparse.Namespace, ctx: Context) -> Result:
    service.record_outcome(ctx.store, args.job_id, args.passed, _split(args.repeated), ctx.now)
    return {"job_id": args.job_id, "passed": args.passed}, f"recorded {args.job_id}"


def _audit(args: argparse.Namespace, ctx: Context) -> Result:
    exists = (lambda path: _exists_inside(args.repo, path)) if args.repo else None
    report = service.audit_store(ctx.store, ctx.settings, ctx.now, exists)
    data = asdict(report)
    lines = ["triage: too many open proposals, review them first"] if data.pop("triage") else []
    lines += [f"{name}: {_show(value)}" for name, value in data.items()]
    return asdict(report), "\n".join(lines)


def _exists_inside(repo: Path, relative: str) -> bool:
    """True when the file is in the repository; a path that leaves it, by `..`, a link or an absolute name, is missing."""
    try:
        root = repo.resolve()
        target = (root / relative).resolve()
        return target.is_relative_to(root) and target.exists()
    except (OSError, RuntimeError):
        return False


def _show(value: Any) -> str:
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False) if value else "-"
    return ", ".join(value) or "-"


def _list(args: argparse.Namespace, ctx: Context) -> Result:
    lessons = service.list_lessons(ctx.store, args.state)
    lines = [
        f"{item.id} [{item.state}/{item.level}] x{item.occurrences} {item.total_minutes:g}min {item.title}"
        for item in lessons
    ]
    return [asdict(item) for item in lessons], "\n".join(lines)


def _split(text: str, spaces: bool = False) -> list[str]:
    if spaces:
        return text.replace(",", " ").split()
    return [part.strip() for part in text.split(",") if part.strip()]


_COMMANDS: dict[str, Callable[[argparse.Namespace, Context], Result]] = {
    "register": _register,
    "replace": _replace,
    "search": _search,
    "extract": _extract,
    "mark": _mark,
    "outcome": _outcome,
    "audit": _audit,
    "list": _list,
}
