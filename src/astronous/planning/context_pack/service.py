"""Wires the pieces: gather facts, choose, compose, write the pack, and answer freshness questions.

This is the only module that writes: `<output_dir>/<id>.md` and `<id>.json`, atomically, and in the store of `lessons`
the ones the pack handed out.
"""

import hashlib
import time
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

from astronous.common.errors import ConfigError, StateError
from astronous.common.files import exclusive_lock, read_json, read_yaml, write_json, write_text
from astronous.knowledge.lessons.service import note_given
from astronous.knowledge.lessons.store import Store as LessonStore
from astronous.planning.context_pack.compose import compose, effective_budget
from astronous.planning.context_pack.freshness import LESSON_NEW, MESSAGE_NEW, Change, Snapshot, differences
from astronous.planning.context_pack.items import GOAL, build_items
from astronous.planning.context_pack.model import MODES, Facts, Item, Lesson, Message
from astronous.planning.context_pack.select import (
    RelatedNeighbor,
    active_messages,
    applicable_lessons,
    related_neighbors,
)
from astronous.planning.context_pack.settings import Settings
from astronous.planning.context_pack.sources import Runtime, UnknownTaskError, check_task_id, gather
from astronous.planning.context_pack.text import hide_secrets, mask_prefixes, neutralize_commands

_MESSAGE_CHARS_IN_DELTA = 400


@dataclass(frozen=True)
class PackRequest:
    """What to build, and the options that change the text. Stored in the manifest to rebuild the facts later."""

    task_id: str
    mode: str = "build"
    budget_bytes: int | None = None
    budget_tokens: int | None = None
    environment: str | None = None
    neutralize_slash: bool = False
    mask_paths: bool = False
    input_path: str | None = None
    embedded: bool = False
    """The pack goes into a prompt that states the task and marks data by itself, so it repeats neither."""


@dataclass(frozen=True)
class Selection:
    messages: tuple[Message, ...]
    lessons: tuple[Lesson, ...]
    related: tuple[RelatedNeighbor, ...]


def build_pack(request: PackRequest, settings: Settings, runtime: Runtime) -> dict[str, Any]:
    """Write the pack for one task and return its manifest.

    Raises:
        ConfigError: Unknown task or mode, or an invalid setting.
    """
    if request.mode not in MODES:
        raise ConfigError(f"mode {request.mode!r} is not one of {', '.join(MODES)}")
    if request.input_path:
        request = replace(request, input_path=str(Path(request.input_path).absolute()))
    facts = _facts(request, settings, runtime)
    selection = _select(facts, request, runtime)
    items, omitted = build_items(
        facts, request.mode, selection.messages, selection.lessons, selection.related, settings
    )
    if request.embedded:
        items = [replace(item, source=None) for item in items if item.section != GOAL]
    prefixes = _private_prefixes(facts, runtime) if request.mask_paths or settings.mask_paths else {}
    scrub = _scrubber(prefixes)
    neutralize = request.neutralize_slash or settings.neutralize_slash
    clean = [_clean(item, scrub, neutralize) for item in items]
    omitted = [replace(entry, name=scrub(entry.name)) for entry in omitted]
    limit = effective_budget(
        request.budget_bytes or settings.budget_bytes,
        request.budget_tokens or settings.budget_tokens,
        settings.bytes_per_token,
        settings.min_budget_bytes,
    )
    composition = compose(facts.task.id, request.mode, clean, omitted, limit, settings.reserve_ratio)
    snapshot = _snapshot(facts, selection)
    manifest = {
        "id": facts.task.id,
        "mode": request.mode,
        "created_at": runtime.now,
        "base_sha": snapshot.base_sha,
        "fingerprint": hashlib.sha256(composition.markdown.encode("utf-8")).hexdigest()[:16],
        "total_bytes": len(composition.markdown.encode("utf-8")),
        "budget_bytes": limit,
        "truncated": any(entry.reason == "truncated" for entry in composition.omitted),
        "sections": [asdict(section) for section in composition.sections],
        "omitted": [asdict(entry) for entry in composition.omitted],
        "warnings": list(facts.warnings),
        "request": asdict(request),
        "snapshot": snapshot.to_mapping(),
        "seen": {"snapshot": snapshot.to_mapping(), "at": runtime.now},
    }
    output = settings.resolve(settings.output_dir, runtime.home, facts.task.id)
    with _pack_lock(output, facts.task.id):
        write_text(output / f"{facts.task.id}.md", composition.markdown)
        write_json(output / f"{facts.task.id}.json", manifest)
    _note_lessons(composition.markdown, selection, settings, runtime, facts.task.id)
    return manifest


def _note_lessons(
    text: str, selection: Selection, settings: Settings, runtime: Runtime, task_id: str
) -> None:
    """Tell `lessons` which ones this task really received, or its audit could never call one useless."""
    given = [lesson.id for lesson in selection.lessons if f"- [{lesson.id}] (" in text]
    path = settings.resolve(settings.lessons_file, runtime.home, task_id)
    if given and path.is_file():
        note_given(LessonStore(path.parent), given, task_id, runtime.now)


def pack_status(task_id: str, settings: Settings, runtime: Runtime) -> dict[str, Any]:
    """Compare the stored pack with the facts of now: `{"id", "fresh", "reasons"}`."""
    manifest = _stored_manifest(task_id, settings, runtime)
    request = PackRequest(**manifest["request"])
    try:
        facts = _facts(request, settings, runtime)
    except UnknownTaskError:
        return {"id": task_id, "fresh": False, "reasons": ["the task no longer exists"]}
    current = _snapshot(facts, _select(facts, request, runtime))
    reasons = [
        change.describe() for change in differences(Snapshot.from_mapping(manifest["snapshot"]), current)
    ]
    return {"id": task_id, "fresh": not reasons, "reasons": reasons}


def pack_delta(task_id: str, settings: Settings, runtime: Runtime) -> list[str]:
    """Lines about what is new since the pack or the last delta, and record that they were seen.

    Called twice in a row, the second call returns only the "nothing new" line, also when both run at once.
    """
    output = settings.resolve(settings.output_dir, runtime.home, check_task_id(task_id))
    with _pack_lock(output, task_id):
        manifest = _stored_manifest(task_id, settings, runtime)
        request = PackRequest(**manifest["request"])
        facts = _facts(request, settings, runtime)
        current = _snapshot(facts, _select(facts, request, runtime))
        seen = manifest["seen"]
        changes = differences(Snapshot.from_mapping(seen["snapshot"]), current)
        prefixes = _private_prefixes(facts, runtime) if request.mask_paths or settings.mask_paths else {}
        details = _delta_details(facts)
        scrub = _scrubber(prefixes)
        neutralize = request.neutralize_slash or settings.neutralize_slash
        lines = [_delta_line(change, details, scrub, neutralize) for change in changes]
        manifest["seen"] = {"snapshot": current.to_mapping(), "at": runtime.now}
        write_json(output / f"{task_id}.json", manifest)
    return lines or [f"nothing new since {time.strftime('%H:%M', time.gmtime(seen['at']))} UTC"]


def _pack_lock(output: Path, task_id: str) -> AbstractContextManager[None]:
    """Serialize the writers of one task's files: a build and a delta must not overwrite each other."""
    return exclusive_lock(output.with_name(f"{output.name}.locks") / f"{task_id}.lock")


def _facts(request: PackRequest, settings: Settings, runtime: Runtime) -> Facts:
    return gather(request.task_id, request.mode, settings, runtime, _overrides(request.input_path))


def _overrides(input_path: str | None) -> Mapping[str, Any]:
    if not input_path:
        return {}
    document = read_yaml(Path(input_path))
    if document is None and not Path(input_path).is_file():
        raise ConfigError(f"input file {input_path} does not exist; fix the path or drop --input")
    if document is not None and not isinstance(document, Mapping):
        raise ConfigError(f"input file {input_path} must be a mapping of sources")
    return document or {}


def _select(facts: Facts, request: PackRequest, runtime: Runtime) -> Selection:
    own_files = facts.state.touched if facts.state else ()
    targets = tuple(target.name for target in facts.targets)
    return Selection(
        active_messages(facts.messages, facts.task.id, runtime.now),
        applicable_lessons(facts.lessons, facts.task, (*own_files, *targets), request.environment),
        related_neighbors(facts.neighbors, facts.task, own_files),
    )


def _snapshot(facts: Facts, selection: Selection) -> Snapshot:
    return Snapshot(
        base_sha=facts.state.base_sha if facts.state else "",
        message_ids=tuple(message.id for message in selection.messages),
        lesson_ids=tuple(lesson.id for lesson in selection.lessons),
        shared_files=tuple(sorted(f"{n.id}:{name}" for n in selection.related for name in n.shared_files)),
        rules=tuple((rule.path, rule.digest) for rule in facts.rules),
    )


def _stored_manifest(task_id: str, settings: Settings, runtime: Runtime) -> dict[str, Any]:
    path = settings.resolve(settings.output_dir, runtime.home, check_task_id(task_id)) / f"{task_id}.json"
    manifest: dict[str, Any] | None = read_json(path)
    if manifest is None:
        raise StateError(f"there is no pack for task {task_id!r}; run `build {task_id}` first")
    try:
        with path.with_suffix(".md").open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()[:16]
    except FileNotFoundError as error:
        raise StateError(f"missing pack text; run `build {task_id}` again") from error
    if digest != manifest.get("fingerprint"):
        raise StateError(f"pack text does not match {path}; run `build {task_id}` again")
    return manifest


def _private_prefixes(facts: Facts, runtime: Runtime) -> dict[str, str]:
    return {
        str(facts.workspace): "<workspace>",
        str(runtime.home): "<home>",
        str(runtime.user_home): "<user>",
    }


def _scrubber(prefixes: Mapping[str, str]) -> Callable[[str], str]:
    """Hide secrets and mask private path prefixes in any text that reaches the pack."""
    return lambda text: mask_prefixes(hide_secrets(text), prefixes)


def _clean(item: Item, scrub: Callable[[str], str], neutralize: bool) -> Item:
    text = scrub(item.text.strip())
    return Item(
        item.section,
        scrub(item.name) if item.name else None,
        neutralize_commands(text) if neutralize else text,
        item.keep,
        scrub(item.source) if item.source else None,
    )


def _delta_details(facts: Facts) -> dict[tuple[str, str], str]:
    """The text each new message or lesson adds to a delta, by kind and id; the first of an id wins."""
    details = {(LESSON_NEW, lesson.id): lesson.rule for lesson in reversed(facts.lessons)}
    details |= {(MESSAGE_NEW, message.id): message.text for message in reversed(facts.messages)}
    return details


def _delta_line(
    change: Change, details: Mapping[tuple[str, str], str], scrub: Callable[[str], str], neutralize: bool
) -> str:
    """One line: a message may not start a line of its own, so its breaks become spaces."""
    detail = " ".join(scrub(details.get((change.kind, change.key), "")).split())
    if change.kind == MESSAGE_NEW:
        detail = detail[:_MESSAGE_CHARS_IN_DELTA]
    line = scrub(change.describe()) + (f": {detail}" if detail else "")
    return neutralize_commands(line) if neutralize else line
