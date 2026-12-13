"""Decides a batch from facts already read: logs, frames and reference frames in, a verdict out.

Pure: it opens no file and runs no process. Reading the facts is `facts.py`; rendering is `report.py`.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field

from astronous.quality.visual_check.catalog import Catalog, Scene
from astronous.quality.visual_check.images import Frame
from astronous.quality.visual_check.measures import (
    Radiometry,
    broken_reason,
    difference,
    radiometry,
    region_indices,
)
from astronous.quality.visual_check.presence import PresenceResult, measure_presence

PASS, FAIL, ENVIRONMENT = "PASS", "FAIL", "ENVIRONMENT"
EXIT_CODES = {PASS: 0, FAIL: 1, ENVIRONMENT: 2}

_PRESENCE_CODES = {
    "region": "missing_expected",
    "must_differ": "missing_expected",
    "must_match": "changed_while_off",
}


@dataclass(frozen=True)
class SequenceFrame:
    """One frame of a stability run: `frame` is None when the file is missing (`error` is None) or unreadable."""

    number: int
    frame: Frame | None
    error: str | None


@dataclass(frozen=True)
class SceneFacts:
    """What was found on disk for one scene. A missing log or frame is None, never an empty value."""

    log: str | None = None
    image_path: str | None = None
    frame: Frame | None = None
    frame_error: str | None = None
    reference: Frame | None = None
    reference_error: str | None = None
    sequence: tuple[SequenceFrame, ...] = ()


@dataclass(frozen=True)
class Comparison:
    mean_difference: float
    percent_changed: float
    triage: str


@dataclass(frozen=True)
class StabilityResult:
    """`share` is the highest percent of points that change between neighbours; `baseline` is the stored limit."""

    share: float
    baseline: float
    pairs: int


@dataclass(frozen=True)
class SceneResult:
    """`state` is passed, warning, failed (a defect) or environment (data missing: capture again)."""

    id: str
    profile: str
    mode: str
    state: str
    validation_errors: int | None
    validation_warnings: int | None
    image: str | None
    radiometry: Radiometry | None
    comparison: Comparison | None
    stability: StabilityResult | None
    presences: tuple[PresenceResult, ...]
    problems: tuple[str, ...]
    warnings: tuple[str, ...]


@dataclass(frozen=True)
class Summary:
    total: int
    passed: int
    failed: int
    environment: int
    warnings: int
    validation_errors_total: int


@dataclass(frozen=True)
class BatchResult:
    """`required` are the blocking scenes; `missing` are those without a frame."""

    batch: str
    verdict: str
    exit_code: int
    summary: Summary
    required: tuple[str, ...]
    missing: tuple[str, ...]
    scenes: tuple[SceneResult, ...]


@dataclass
class _Draft:
    scene: Scene
    facts: SceneFacts
    failures: list[str] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    validation_errors: int | None = None
    validation_warnings: int | None = None
    radiometry: Radiometry | None = None
    comparison: Comparison | None = None
    stability: StabilityResult | None = None
    presences: list[PresenceResult] = field(default_factory=list)


def evaluate(catalog: Catalog, batch: str, facts: Mapping[str, SceneFacts]) -> BatchResult:
    """Judge every scene of the catalog; the same facts always give the same result, in any order."""
    drafts = [_Draft(scene, facts.get(scene.id, SceneFacts())) for scene in catalog.scenes]
    for draft in drafts:
        _check_log(catalog, draft)
        _check_frame(catalog, draft)
        _check_stability(draft)
    frames = {draft.scene.id: draft.facts.frame for draft in drafts if draft.facts.frame is not None}
    for draft in drafts:
        _check_presences(catalog, draft, frames)
    scenes = tuple(_finish(draft) for draft in drafts)
    return _batch_result(batch, scenes)


def _check_log(catalog: Catalog, draft: _Draft) -> None:
    log = draft.facts.log
    if log is None:
        draft.gaps.append("missing_log: no log file for this capture")
        return
    crash = catalog.exit_pattern.search(log)
    if crash:
        draft.failures.append(f"process_failed: {crash[0]}")
    summaries = list(catalog.validation_pattern.finditer(log))
    if not summaries:
        draft.gaps.append("no_validation_summary: the log has no validation summary; that is not zero errors")
        return
    draft.validation_errors = max(int(summary["errors"]) for summary in summaries)
    draft.validation_warnings = max(int(summary.groupdict().get("warnings") or 0) for summary in summaries)
    if draft.validation_errors:
        draft.failures.append(f"validation_errors: {draft.validation_errors} validation errors")


def _check_frame(catalog: Catalog, draft: _Draft) -> None:
    facts = draft.facts
    if facts.image_path is None:
        draft.gaps.append(f"missing_image: no frame {draft.scene.frame} for this capture")
        return
    if facts.frame is None:
        draft.failures.append(f"broken_image: cannot be read ({facts.frame_error})")
        return
    draft.radiometry = radiometry(facts.frame.pixels)
    reason = broken_reason(draft.radiometry, catalog.sanity)
    if reason:
        draft.failures.append(f"broken_image: {reason}")
    _compare_with_reference(catalog, draft, facts.frame)


def _compare_with_reference(catalog: Catalog, draft: _Draft, frame: Frame) -> None:
    facts = draft.facts
    if facts.reference_error:
        draft.warnings.append(f"reference unreadable: {facts.reference_error}")
    if facts.reference is None:
        return
    if facts.reference.size != frame.size:
        draft.failures.append(
            f"broken_image: resolution {frame.size} differs from the reference {facts.reference.size}"
        )
        return
    mean, percent = difference(frame.pixels, facts.reference.pixels, region_indices(None), 8)
    same = mean <= 3 * catalog.noise and percent <= 0.1
    draft.comparison = Comparison(round(mean, 3), round(percent, 3), "same" if same else "changed")


def _check_stability(draft: _Draft) -> None:
    stability, previous = draft.scene.stability, draft.facts.frame
    if stability is None or previous is None:
        return
    shares: list[float] = []
    for item in draft.facts.sequence:
        if item.frame is None:
            if item.error:
                draft.failures.append(f"broken_image: cannot read frame {item.number} ({item.error})")
            else:
                draft.gaps.append(f"missing_image: no frame {item.number} for this capture")
            return
        if item.frame.size != previous.size:
            draft.failures.append(
                f"broken_image: frame {item.number} is {item.frame.size}, not {previous.size}"
            )
            return
        _, percent = difference(
            previous.pixels, item.frame.pixels, region_indices(None), stability.threshold
        )
        shares.append(percent)
        previous = item.frame
    if not shares:
        draft.gaps.append(f"missing_image: no frames after frame {draft.scene.frame} for the stability check")
        return
    share = max(shares)
    draft.stability = StabilityResult(round(share, 3), stability.baseline, len(shares))
    if share > stability.baseline:
        draft.failures.append(
            f"unstable_sequence: {round(share, 3)}% of points change between neighbours, "
            f"above the stored baseline {stability.baseline}%"
        )


def _check_presences(catalog: Catalog, draft: _Draft, frames: Mapping[str, Frame]) -> None:
    frame = draft.facts.frame
    if frame is None:
        return
    for presence in draft.scene.presences:
        result = measure_presence(presence, frame, frames, draft.facts.reference, catalog.noise)
        draft.presences.append(result)
        mode = presence.mode or draft.scene.mode
        if result.passed is None:
            blocks = mode == "block" and presence.target is not None
            (draft.gaps if blocks else draft.warnings).append(f"{presence.name}: {result.expected}")
        elif not result.passed:
            bucket = draft.failures if mode == "block" else draft.warnings
            bucket.append(f"{_PRESENCE_CODES[presence.kind]}: {presence.name} {dict(result.measured or {})}")


def _finish(draft: _Draft) -> SceneResult:
    failures, gaps, warnings = draft.failures, draft.gaps, draft.warnings
    if draft.scene.mode == "report":
        failures, gaps, warnings = [], [], warnings + failures + gaps
    state = "failed" if failures else "environment" if gaps else "warning" if warnings else "passed"
    return SceneResult(
        id=draft.scene.id,
        profile=draft.scene.profile,
        mode=draft.scene.mode,
        state=state,
        validation_errors=draft.validation_errors,
        validation_warnings=draft.validation_warnings,
        image=draft.facts.image_path,
        radiometry=draft.radiometry,
        comparison=draft.comparison,
        stability=draft.stability,
        presences=tuple(draft.presences),
        problems=tuple(failures + gaps),
        warnings=tuple(warnings),
    )


def _batch_result(batch: str, scenes: tuple[SceneResult, ...]) -> BatchResult:
    blocking = [scene for scene in scenes if scene.mode == "block"]
    if any(scene.state == "failed" for scene in blocking):
        verdict = FAIL
    elif any(scene.state == "environment" for scene in blocking):
        verdict = ENVIRONMENT
    else:
        verdict = PASS

    def count(state: str) -> int:
        return sum(scene.state == state for scene in scenes)

    summary = Summary(
        total=len(scenes),
        passed=count("passed"),
        failed=count("failed"),
        environment=count("environment"),
        warnings=count("warning"),
        validation_errors_total=sum(scene.validation_errors or 0 for scene in scenes),
    )
    return BatchResult(
        batch=batch,
        verdict=verdict,
        exit_code=EXIT_CODES[verdict],
        summary=summary,
        required=tuple(scene.id for scene in blocking),
        missing=tuple(scene.id for scene in blocking if scene.image is None),
        scenes=scenes,
    )
