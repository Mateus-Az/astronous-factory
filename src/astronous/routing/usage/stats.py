"""Small order statistics shared by the report and the forecast."""

import math
import statistics
from collections.abc import Iterable


def median(values: Iterable[float]) -> float | None:
    """Return the median, or None when there is nothing to measure."""
    items = list(values)
    return statistics.median(items) if items else None


def upper_quartile(values: Iterable[float]) -> float | None:
    """Return the 75th percentile by nearest rank, or None when there is nothing to measure."""
    items = sorted(values)
    return items[math.ceil(len(items) * 3 / 4) - 1] if items else None
