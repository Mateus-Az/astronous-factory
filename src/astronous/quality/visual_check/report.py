"""Turns a `BatchResult` into JSON-ready data and a short text a person or an agent can read in one look."""

import dataclasses
from typing import Any

from astronous.quality.visual_check.evaluate import BatchResult, SceneResult

_MAX_LINES = 25
_MAX_NOTE = 150
_ATTENTION = {state: rank for rank, state in enumerate(("failed", "environment", "warning", "passed"))}


def to_dict(result: BatchResult) -> dict[str, Any]:
    return dataclasses.asdict(result)


def to_markdown(result: BatchResult) -> str:
    """Summarize the batch in at most 25 lines: failed scenes first, then missing data, warnings and passed.

    A scene shows its line and first two notes. Scenes that do not fit are counted in the last line.
    """
    summary = result.summary
    lines = [
        f"# Visual check of batch {result.batch}: {result.verdict}",
        f"{summary.total} scenes: {summary.passed} ok, {summary.failed} failed, {summary.environment} missing data, "
        f"{summary.warnings} with warnings; validation errors: {summary.validation_errors_total}",
        "",
    ]
    entries = [_scene_entry(scene) for scene in sorted(result.scenes, key=_attention_rank)]
    shown = 0
    for entry in entries:
        reserved = 0 if shown + 1 == len(entries) else 1
        if len(lines) + len(entry) + reserved > _MAX_LINES:
            break
        lines.extend(entry)
        shown += 1
    if shown < len(entries):
        lines.append(f"... {len(entries) - shown} more scenes not shown; the JSON result lists them all")
    return "\n".join(lines) + "\n"


def _attention_rank(scene: SceneResult) -> int:
    return _ATTENTION.get(scene.state, len(_ATTENTION))


def _scene_entry(scene: SceneResult) -> list[str]:
    notes = (scene.problems + scene.warnings)[:2]
    return [_scene_line(scene), *(f"    ! {note[:_MAX_NOTE]}" for note in notes)]


def _scene_line(scene: SceneResult) -> str:
    line = f"- {scene.id} [{scene.profile}/{scene.mode}] {scene.state} validation_errors={scene.validation_errors}"
    if scene.comparison:
        line += f" vs_reference={scene.comparison.triage}"
    return line
