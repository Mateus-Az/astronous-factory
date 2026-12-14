"""Measures one presence rule against a frame: "what had to appear, appears".

It reports a measurement and the expectation; whether that blocks a batch is decided elsewhere.
"""

from collections.abc import Mapping
from dataclasses import dataclass

from astronous.quality.visual_check.catalog import Presence
from astronous.quality.visual_check.images import Frame
from astronous.quality.visual_check.measures import difference, region_activity, region_indices

# A difference this small, in share of points, counts as "unchanged" for must_match.
_MATCH_MAX_PERCENT_CHANGED = 0.1


@dataclass(frozen=True)
class PresenceResult:
    """`passed` is None when the comparison frame is missing or has another resolution."""

    name: str
    kind: str
    passed: bool | None
    measured: Mapping[str, float] | None
    expected: str


def measure_presence(
    presence: Presence, frame: Frame, others: Mapping[str, Frame], reference: Frame | None, noise: float
) -> PresenceResult:
    """Check one rule. `others` are the frames of the same batch by scene id; `reference` is the earlier frame."""
    if presence.kind == "region":
        return _region(presence, frame)
    other = others.get(presence.target) if presence.target else reference
    if other is None or other.size != frame.size:
        detail = "no comparison frame (target or reference missing, or of another resolution)"
        return PresenceResult(presence.name, presence.kind, None, None, detail)
    if presence.kind == "must_differ":
        return _must_differ(presence, frame, other)
    return _must_match(presence, frame, other, noise)


def _region(presence: Presence, frame: Frame) -> PresenceResult:
    percent, contrast = region_activity(
        frame.pixels, region_indices(presence.box), presence.min_luma, presence.min_saturation
    )
    expected = (
        f"at least {presence.min_percent} % lit points and contrast of at least {presence.min_contrast}"
    )
    measured = {"percent": round(percent, 2), "luma_spread": round(contrast, 4)}
    passed = percent >= presence.min_percent and contrast >= presence.min_contrast
    return PresenceResult(presence.name, presence.kind, passed, measured, expected)


def _must_differ(presence: Presence, frame: Frame, other: Frame) -> PresenceResult:
    mean, percent = difference(
        frame.pixels, other.pixels, region_indices(presence.box), presence.lsb_threshold
    )
    expected = f"at least {presence.min_percent} % of points above {presence.lsb_threshold} LSB"
    measured = {"mean_difference": round(mean, 3), "percent_changed": round(percent, 3)}
    return PresenceResult(presence.name, presence.kind, percent >= presence.min_percent, measured, expected)


def _must_match(presence: Presence, frame: Frame, other: Frame, noise: float) -> PresenceResult:
    mean, percent = difference(
        frame.pixels, other.pixels, region_indices(presence.box), presence.lsb_threshold
    )
    allowed = max(3 * noise, presence.max_mean_difference)
    expected = (
        f"mean difference of at most {allowed} and at most {_MATCH_MAX_PERCENT_CHANGED} % of points changed"
    )
    measured = {"mean_difference": round(mean, 3), "percent_changed": round(percent, 3)}
    passed = mean <= allowed and percent <= _MATCH_MAX_PERCENT_CHANGED
    return PresenceResult(presence.name, presence.kind, passed, measured, expected)
