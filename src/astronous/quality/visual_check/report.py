"""Turns a `BatchResult` into JSON-ready data and a short text a person or an agent can read in one look."""

import dataclasses
from collections.abc import Mapping
from typing import Any

from astronous.quality.visual_check.evaluate import PASS, BatchResult, SceneResult

_MAX_LINES = 25
_MAX_NOTE = 150
_ATTENTION = {state: rank for rank, state in enumerate(("failed", "environment", "warning", "passed"))}


def to_dict(result: BatchResult, commits: Mapping[str, str]) -> dict[str, Any]:
    """Return the result as evidence. `commits` maps each request of the batch to its commit; frames cannot say it."""
    return {
        **dataclasses.asdict(result),
        "passed": result.verdict == PASS,
        "commits": dict(commits),
    }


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
    return [_scene_line(scene), *(f"    ! {_one_line(note)[:_MAX_NOTE]}" for note in notes)]


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _scene_line(scene: SceneResult) -> str:
    line = f"- {scene.id} [{_one_line(scene.profile)}/{scene.mode}] {scene.state} validation_errors={scene.validation_errors}"
    if scene.comparison:
        line += f" vs_reference={scene.comparison.triage}"
    if scene.stability:
        line += f" stability={scene.stability.share}%"
    return line
