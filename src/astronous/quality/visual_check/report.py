"""Turns a `BatchResult` into JSON-ready data and a short text a person or an agent can read in one look."""

import dataclasses
from typing import Any

from astronous.quality.visual_check.evaluate import BatchResult

_MAX_LINES = 25
_MAX_NOTE = 150


def to_dict(result: BatchResult) -> dict[str, Any]:
    return dataclasses.asdict(result)


def to_markdown(result: BatchResult) -> str:
    """Summarize the batch, one line per scene plus its first two notes, in at most 25 lines."""
    summary = result.summary
    lines = [
        f"# Visual check of batch {result.batch}: {result.verdict}",
        f"{summary.total} scenes: {summary.passed} ok, {summary.failed} failed, {summary.environment} missing data, "
        f"{summary.warnings} with warnings; validation errors: {summary.validation_errors_total}",
        "",
    ]
    for scene in result.scenes:
        lines.append(_scene_line(scene))
        lines.extend(f"    ! {note[:_MAX_NOTE]}" for note in (scene.problems + scene.warnings)[:2])
    return "\n".join(lines[:_MAX_LINES]) + "\n"


def _scene_line(scene: Any) -> str:
    line = f"- {scene.id} [{scene.profile}/{scene.mode}] {scene.state} validation_errors={scene.validation_errors}"
    if scene.comparison:
        line += f" vs_reference={scene.comparison.triage}"
    return line
