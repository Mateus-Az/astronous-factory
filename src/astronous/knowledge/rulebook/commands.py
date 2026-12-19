"""The commands: each one reads its options, calls a use case and describes the result for a person and for a script."""

import argparse
import os
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from astronous.common.commands import shown
from astronous.knowledge.rulebook import service
from astronous.knowledge.rulebook.advice import advise, advise_item
from astronous.knowledge.rulebook.change import list_files, whole_tree
from astronous.knowledge.rulebook.describe import (
    change_line,
    explained_data,
    explained_text,
    file_texts,
    first_line,
    item_data,
    kind_of,
    report_data,
    report_lines,
    spoken_time,
)
from astronous.knowledge.rulebook.editor import edit_by_hand
from astronous.knowledge.rulebook.enforce import try_rule
from astronous.knowledge.rulebook.fields import found_check, rule_fields
from astronous.knowledge.rulebook.folders import SKILL_FILE
from astronous.knowledge.rulebook.history import Author
from astronous.knowledge.rulebook.loader import read_item
from astronous.knowledge.rulebook.model import (
    ACTIVE,
    CHECK_KINDS,
    OFF,
    Book,
    Item,
    Rule,
    RulebookError,
    Skill,
)
from astronous.knowledge.rulebook.paths import ProjectFiles
from astronous.knowledge.rulebook.process import run_limited
from astronous.knowledge.rulebook.select import Request
from astronous.knowledge.rulebook.system import script_command
from astronous.knowledge.rulebook.wiring import (
    OwnerRules,
    change_since,
    known_names,
    local_project_files,
    project_files,
)

BLOCKED, NO_ANSWER = 1, 2
_SHOWN_CHANGES = 10


@dataclass(frozen=True)
class Context:
    """What every command needs, wired once in `cli.main`."""

    home: Path
    owner: OwnerRules
    options: argparse.Namespace
    author: Author
    editor: str


@dataclass(frozen=True)
class Answer:
    data: Any
    """For `--json`."""
    text: str
    code: int = 0


def add(ctx: Context) -> Answer:
    options = ctx.options
    fields = rule_fields(options)
    if options.enforce and not any(kind in fields for kind in CHECK_KINDS):
        fields |= found_check(options.text)
    key = service.add_rule(ctx.owner.rulebook, options.text, fields, options.name, ctx.author)
    item = ctx.owner.rulebook.current().find(key)
    return _describe_new(ctx, [item])


def bring_in(ctx: Context) -> Answer:
    done = service.import_items(ctx.owner.rulebook, ctx.options.source, ctx.options.replace, ctx.author)
    book = ctx.owner.rulebook.current()
    answer = _describe_new(ctx, [book.find(key) for key in done.added])
    same = [f"{key} was already here" for key in done.unchanged]
    return Answer(asdict(done), "\n".join([*filter(None, [answer.text]), *same]))


def edit(ctx: Context) -> Answer:
    options = ctx.options
    fields = rule_fields(options)
    if fields or options.text is not None:
        key = service.edit_fields(ctx.owner.rulebook, options.name, fields, options.text, ctx.author)
    else:
        key = edit_by_hand(ctx.owner.rulebook, options.name, ctx.editor, ctx.author)
    if not key:
        return Answer({"changed": False}, "nothing changed")
    return _describe_new(ctx, [ctx.owner.rulebook.current().find(key)], "changed")


def turn_on(ctx: Context) -> Answer:
    item = service.set_state(ctx.owner.rulebook, ctx.options.name, ACTIVE, ctx.author)
    return _describe_new(ctx, [ctx.owner.rulebook.current().find(item.key)], "turned on")


def turn_off(ctx: Context) -> Answer:
    item = service.set_state(ctx.owner.rulebook, ctx.options.name, OFF, ctx.author)
    return Answer(
        {"key": item.key, "state": OFF}, f"turned off {item.key}; `on {item.name}` or `undo` brings it back"
    )


def undo(ctx: Context) -> Answer:
    entry, kept = service.undo(ctx.owner.rulebook, ctx.options.name, ctx.author)
    book = ctx.owner.rulebook.current()
    lines = [
        f"undone: {entry.action}" + (f" by {entry.who}, {spoken_time(entry.at)}" if entry.number else "")
    ]
    states = {item.key: item.state for item in book.items}
    for key in entry.items:
        plain = key.removeprefix("permission/")
        lines.append(f"  {plain} is {states.get(plain, 'gone')} now")
    lines += [f"  the text that was there is kept in {path}" for path in kept]
    return Answer({"undone": asdict(entry), "kept": list(map(str, kept))}, "\n".join(dict.fromkeys(lines)))


def allow(ctx: Context) -> Answer:
    item = ctx.owner.book(ctx.options.project, ctx.options.folder).find(ctx.options.name)
    service.allow(ctx.owner.rulebook, item, ctx.author)
    what = f"the command `{shown(item.check.value)}`" if isinstance(item, Rule) and item.check else ""
    what = what or f"the scripts {', '.join(getattr(item, 'scripts', ()))}"
    return Answer(
        {"key": item.key, "allowed": item.permission},
        f"allowed {what} of {item.key}, exactly as they are now; an edit needs a new permission",
    )


def list_items(ctx: Context) -> Answer:
    book = ctx.owner.rulebook.current()
    rows = [(item.state, kind_of(item), item.name, str(item.scope), first_line(item)) for item in book.items]
    widths = [max((len(row[column]) for row in rows), default=0) for column in range(4)]
    lines = [
        "  ".join([*(cell.ljust(w) for cell, w in zip(row, widths, strict=False)), row[4]]) for row in rows
    ]
    lines = lines or ['no rules yet; write one with `add "SENTENCE"`']
    lines += [f"PROBLEM {problem}" for problem in book.problems]
    data = {
        "items": [item_data(item) for item in book.items],
        "problems": [asdict(one) for one in book.problems],
    }
    return Answer(data, "\n".join(lines))


def show(ctx: Context) -> Answer:
    book = ctx.owner.rulebook.current()
    item = book.find(ctx.options.name)
    files = ctx.owner.rulebook.files(item)
    changes = ctx.owner.rulebook.changes(item.key)
    lines = [f"{item.key}: {item.state}, {kind_of(item)}, for {item.scope}", *file_texts(item, files)]
    lines += [
        "changes, newest first:",
        *(change_line(entry) for entry in changes[: -_SHOWN_CHANGES - 1 : -1]),
    ]
    lines += _notes(ctx, item, book)
    texts = {path: content.decode("utf-8", errors="replace") for path, content in files.items()}
    return Answer(
        {**item_data(item), "files": texts, "changes": [asdict(entry) for entry in changes]}, "\n".join(lines)
    )


def check(ctx: Context) -> Answer:
    book = ctx.owner.book(ctx.options.project, ctx.options.folder)
    notes = advise(book, known_names(ctx.home), _project_sources(ctx))
    lines = [*(f"PROBLEM {problem}" for problem in book.problems), *(f"note: {note}" for note in notes)]
    active = sum(item.state == ACTIVE for item in book.items)
    lines.append(f"{len(book.problems)} problem(s); {active} of {len(book.items)} rules and skills are on")
    data = {"problems": [asdict(one) for one in book.problems], "notes": notes}
    return Answer(data, "\n".join(lines), BLOCKED if book.problems else 0)


def _project_sources(ctx: Context) -> ProjectFiles:
    """Return the files a path pattern is judged by: the configured projects and the copy a person gave."""
    by_name = local_project_files(ctx.home)
    found = project_files(ctx.options.folder) if ctx.options.folder else None
    if found and ctx.options.project:
        by_name[ctx.options.project] = found[1]
    elif found:
        return ProjectFiles(by_name, found[1])
    if ctx.options.project:
        by_name = {name: files for name, files in by_name.items() if name == ctx.options.project}
    return ProjectFiles(by_name)


def explain(ctx: Context) -> Answer:
    options = ctx.options
    request = Request(options.project, options.role, options.stage, tuple(options.path), options.provider)
    book, selection, rendering = ctx.owner.explain(request, options.folder)
    text = explained_text(selection, rendering, book)
    if options.project in ctx.owner.settings.trusted_projects and not options.folder:
        text = f"{options.project} may carry rules of its own; add --folder to count them\n{text}"
    return Answer(explained_data(selection, rendering), text)


def attempt(ctx: Context) -> Answer:
    book = ctx.owner.rulebook.current()
    item = book.find(ctx.options.name)
    if not isinstance(item, Rule) or item.check is None:
        raise RulebookError(
            f"{item.key} blocks nothing, so there is nothing to try; see `edit {item.name} --help`"
        )
    folder = ctx.options.on
    if not folder.is_dir():
        raise RulebookError(f"{folder} is not a folder")
    root, files = project_files(folder) or (folder, list_files(folder))
    report = try_rule(item, book, whole_tree(root, files), ctx.owner.runner)
    found = len(report.findings)
    head = f"{item.name} looked at {len(files)} file(s) of {root} and would block {found} place(s) today"
    if report.unanswered:
        head = f"{item.name} gives no answer"
    lines = [head, *report_lines(report, with_rule=False)]
    if item.state != ACTIVE and not report.unanswered:
        lines.append(f"turn it on with `on {item.name}`; only lines that a change adds are judged then")
    return Answer(report_data(report), "\n".join(lines), NO_ANSWER if report.unanswered else 0)


def gate(ctx: Context) -> Answer:
    options = ctx.options
    change = change_since(options.folder, options.base)
    report = ctx.owner.judge(options.project, change)
    head = f"rulebook: {report.outcome}; {len(report.checked)} rule(s) on {len(change.paths)} changed file(s)"
    code = {"passed": 0, "blocked": BLOCKED}.get(report.outcome, NO_ANSWER)
    lines = [
        head,
        *report_lines(report, with_rule=True),
        *(f"  PROBLEM {one}" for one in ctx.owner.book(options.project, change.folder).problems),
    ]
    return Answer(report_data(report), "\n".join(lines), code)


def read(ctx: Context) -> Answer:
    name, wanted = ctx.options.name, ctx.options.file or SKILL_FILE
    skill = _skill(ctx, name)
    files = {
        path.removeprefix(f"{skill.key}/"): content
        for path, content in ctx.owner.rulebook.files(skill).items()
    }
    if wanted not in files:
        raise RulebookError(f"{skill.key} has no file {wanted!r}; it has {', '.join(sorted(files))}")
    text = files[wanted].decode("utf-8", errors="replace").rstrip("\n")
    others = sorted(files.keys() - {SKILL_FILE})
    if wanted == SKILL_FILE and others:
        text += f"\n\nOther files, each with `read {skill.name} FILE`: {', '.join(others)}"
    return Answer({"text": text, "files": others}, text)


def run(ctx: Context) -> Answer:
    """Run a copy made from the content that was allowed, so an edit between the check and the start changes nothing."""
    skill = _skill(ctx, ctx.options.name)
    files = ctx.owner.rulebook.files(skill)
    stored = read_item(skill.key, files)
    book = ctx.owner.rulebook.current()
    if ctx.options.script not in skill.scripts:
        raise RulebookError(
            f"{skill.key} has no script {ctx.options.script!r}; it has {', '.join(skill.scripts) or 'none'}"
        )
    if not stored.permission or book.allowed.get(skill.key) != stored.permission:
        raise RulebookError(
            f"nobody allowed the scripts of {skill.key} as they are now; a person runs `allow {skill.name}`"
        )
    runs = ctx.owner.rulebook.state / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=runs) as copy:
        for path, content in files.items():
            target = Path(copy) / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        script = Path(copy) / skill.key / ctx.options.script
        script.chmod(0o700)
        done = run_limited(
            script_command(script, ctx.options.arguments), Path.cwd(), ctx.owner.settings.command_seconds
        )
    output = done.output.decode("utf-8", errors="replace").replace(os.linesep, "\n").rstrip("\n")
    return Answer(
        None, f"{output}\n{done.problem}".strip("\n"), NO_ANSWER if done.code is None else done.code
    )


COMMANDS: Mapping[str, Callable[[Context], Answer]] = {
    "add": add,
    "allow": allow,
    "check": check,
    "edit": edit,
    "explain": explain,
    "gate": gate,
    "import": bring_in,
    "list": list_items,
    "off": turn_off,
    "on": turn_on,
    "read": read,
    "run": run,
    "show": show,
    "try": attempt,
    "undo": undo,
}
PERSON_ONLY = ("add", "allow", "edit", "import", "off", "on", "undo")


def _skill(ctx: Context, name: str) -> Skill:
    key = name if name.startswith("skills/") else f"skills/{name}"
    item = ctx.owner.rulebook.current().find(key)
    if not isinstance(item, Skill) or item.state != ACTIVE:
        raise RulebookError(f"{item.key} is {item.state}, so it is not for use")
    return item


def _describe_new(ctx: Context, items: list[Item], verb: str = "added") -> Answer:
    book, lines = ctx.owner.rulebook.current(), []
    for item in items:
        lines.append(f"{verb} {item.key} ({kind_of(item)}, {item.state}) for {item.scope}")
        if item.state == ACTIVE:
            lines.append("  in use from the next task on")
        elif isinstance(item, Rule) and item.check:
            lines.append(f"  it blocks: {item.check}")
            lines.append(f"  next: `try {item.name} --on PROJECT_FOLDER`, then `on {item.name}`")
        lines += _notes(ctx, item, book)
    data = [item_data(item) for item in items]
    return Answer(data[0] if len(data) == 1 else data, "\n".join(lines))


def _notes(ctx: Context, item: Item, book: Book) -> list[str]:
    return [f"  note: {line}" for line in advise_item(item, book, known_names(ctx.home))]
