"""Adds the verdict of `quality.visual_check` to the evidence a job left, so that a person sees it beside the frames.

It judges only frames of this run: one that came with the repository proves nothing.
"""

import hashlib
from collections.abc import Iterator, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from astronous.adapters import Cause
from astronous.common.files import write_json, write_text
from astronous.quality.visual_check import evaluate, facts, report
from astronous.quality.visual_check.catalog import Catalog, parse_catalog
from astronous.worker.evidence import Found
from astronous.worker.model import Evidence

_REPORTS = ("visual_check.md", "visual_check.json")


def judge_frames(
    rules: Mapping[str, Any], folder: Path, subject: str, found: Found
) -> tuple[Cause, str, Found]:
    """Return `ok`, `exit` or no answer, why, and the evidence with the reports of the check.

    Args:
        rules: `rules.visual_check`.
        folder: The folder of the job; its `tree` has the frames, and the reports go beside it.
        subject: What the frames are about, for the title of the report.
        found: The evidence so far.
    """
    catalog = parse_catalog(rules)
    tree = (folder / "tree").resolve()
    # LIMIT: one folder of captures, so every variant of the gate needs scenes of its own; add a placeholder for more.
    captures = (tree / catalog.captures).resolve()
    if not captures.is_dir() or not captures.is_relative_to(tree):
        return Cause.OK, "", found
    started = (folder / "started").stat().st_mtime_ns
    old = [
        str(path.relative_to(captures)) for path in _read_files(catalog, captures) if _age(path) <= started
    ]
    if old:
        return Cause.INVALID_OUTPUT, f"these captures came with the repository: {', '.join(old[:5])}", found
    # LIMIT: about a second for each large frame, inside the worker; move it to a process when scenes are many.
    result = evaluate.evaluate(catalog, subject, facts.read_facts(catalog, captures))
    text = report.to_markdown(result)
    write_text(folder / _REPORTS[0], text)
    write_json(folder / _REPORTS[1], report.to_dict(result, {}))
    causes = {evaluate.PASS: Cause.OK, evaluate.FAIL: Cause.EXIT}
    cause = causes.get(result.verdict, Cause.INVALID_OUTPUT)
    return cause, "" if cause is Cause.OK else text, _with_reports(folder, found)


def _read_files(catalog: Catalog, captures: Path) -> Iterator[Path]:
    """Yield the files the check would read."""
    for scene in catalog.scenes:
        if frame := facts.find_frame(captures, scene):
            yield frame
        if (log := captures / scene.id / "log.txt").is_file():
            yield log


def _age(path: Path) -> int:
    return path.stat().st_mtime_ns


def _with_reports(folder: Path, found: Found) -> Found:
    evidence, files = list(found.evidence), dict(found.files)
    for name in _REPORTS:
        data = (folder / name).read_bytes()
        item = Evidence(name, "", hashlib.sha256(data).hexdigest(), len(data))
        evidence.insert(0, item)
        files[item.sha256] = folder / name
    return replace(found, evidence=tuple(evidence), files=files)
