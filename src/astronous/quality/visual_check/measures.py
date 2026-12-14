"""Pure measures over sampled frames: brightness statistics, differences and activity inside a region.

It reads no files and decides nothing; callers compare the numbers with their own limits.
"""

import math
from bisect import bisect_left
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import chain
from operator import mul, sub

from astronous.quality.visual_check.images import GRID_HEIGHT, GRID_WIDTH, Pixel

Box = tuple[float, float, float, float]
"""A region as `(left, top, right, bottom)`, each from 0.0 to 1.0 of the frame."""


@dataclass(frozen=True)
class Sanity:
    """Limits beyond which a frame is black, blown out or flat."""

    min_mean_luma: float = 0.015
    min_p99_luma: float = 0.04
    max_white_percent: float = 25.0
    max_median_luma: float = 0.96
    min_luma_spread: float = 0.005
    min_percentile_range: float = 0.02


@dataclass(frozen=True)
class Radiometry:
    """Brightness statistics of a whole frame; luma runs from 0.0 to 1.0."""

    mean_luma: float
    p5: float
    p50: float
    p95: float
    p99: float
    luma_spread: float
    white_percent: float


def luma_values(pixels: Sequence[Pixel]) -> list[float]:
    return [(0.299 * red + 0.587 * green + 0.114 * blue) / 255 for red, green, blue in pixels]


def _spread(values: Sequence[float]) -> float:
    count = len(values)
    mean = sum(values) / count
    return math.sqrt(max(sum(map(mul, values, values)) / count - mean * mean, 0.0))


def radiometry(pixels: Sequence[Pixel]) -> Radiometry:
    values = luma_values(pixels)
    ordered, count = sorted(values), len(values)

    def percentile(fraction: float) -> float:
        return round(ordered[min(count - 1, int(fraction * count))], 4)

    return Radiometry(
        mean_luma=round(sum(values) / count, 4),
        p5=percentile(0.05),
        p50=percentile(0.5),
        p95=percentile(0.95),
        p99=percentile(0.99),
        luma_spread=round(_spread(values), 4),
        white_percent=round(100 * (count - bisect_left(ordered, 0.98)) / count, 3),
    )


def broken_reason(measured: Radiometry, sanity: Sanity) -> str | None:
    """Say why a frame cannot be real content, or return None."""
    if measured.mean_luma < sanity.min_mean_luma or measured.p99 < sanity.min_p99_luma:
        return "black frame"
    if measured.white_percent >= sanity.max_white_percent or measured.p50 > sanity.max_median_luma:
        return "blown-out frame"
    if (
        measured.luma_spread < sanity.min_luma_spread
        or measured.p95 - measured.p5 < sanity.min_percentile_range
    ):
        return "flat frame"
    return None


def region_indices(box: Box | None) -> list[int]:
    """List the grid positions inside a box; no box means the whole frame."""
    left, top, right, bottom = box or (0.0, 0.0, 1.0, 1.0)
    first_column, first_row = (
        min(int(left * GRID_WIDTH), GRID_WIDTH - 1),
        min(int(top * GRID_HEIGHT), GRID_HEIGHT - 1),
    )
    last_column = min(max(int(right * GRID_WIDTH), first_column + 1), GRID_WIDTH)
    last_row = min(max(int(bottom * GRID_HEIGHT), first_row + 1), GRID_HEIGHT)
    return [
        row * GRID_WIDTH + column
        for row in range(first_row, last_row)
        for column in range(first_column, last_column)
    ]


def difference(
    first: Sequence[Pixel], second: Sequence[Pixel], indices: Sequence[int], lsb_threshold: int
) -> tuple[float, float]:
    """Return the mean channel difference (0-255) and the percent of points that differ by more than the threshold."""
    chosen_first = [first[index] for index in indices]
    chosen_second = [second[index] for index in indices]
    gaps = list(map(abs, map(sub, chain.from_iterable(chosen_first), chain.from_iterable(chosen_second))))
    over = [[gap > lsb_threshold for gap in gaps[channel::3]] for channel in range(3)]
    changed = sum(map(any, zip(*over, strict=True)))
    return sum(gaps) / len(gaps), 100 * changed / len(indices)


def region_activity(
    pixels: Sequence[Pixel], indices: Sequence[int], min_luma: float, min_saturation: float
) -> tuple[float, float]:
    """Return the percent of lit, colored points in a region and the spread of its luma."""
    selected = [pixels[index] for index in indices]
    values = luma_values(selected)
    active = sum(
        value >= min_luma and _saturation(pixel) >= min_saturation
        for value, pixel in zip(values, selected, strict=True)
    )
    return 100 * active / len(selected), _spread(values)


def _saturation(pixel: Pixel) -> float:
    return (max(pixel) - min(pixel)) / max(max(pixel), 1)
