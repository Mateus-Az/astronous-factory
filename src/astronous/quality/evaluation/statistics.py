"""The arithmetic of a paired comparison: exact test, interval and how many runs are still needed.

Runs are compared only with runs of the same case, so a hard case never counts against the side that met it
more often. The answer is about the cases given; it says nothing about work that no case represents.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from statistics import NormalDist, fmean, variance

POWER = 0.8
"""Chance of seeing a difference that is really there, used to plan how many runs are needed."""


@dataclass(frozen=True)
class CaseCount:
    """Passes of both sides in the same number of runs of one case."""

    runs: int
    baseline: int
    candidate: int


@dataclass(frozen=True)
class Range:
    value: float
    low: float
    high: float


def error_rate_for_look(error_rate: float, look: int) -> float:
    """Return the error rate one look may use so that all looks together stay within `error_rate`.

    Reading the result, adding runs and reading again would otherwise find a difference sooner or later.
    """
    return error_rate / (look * (look + 1))


def exact_p_value(counts: Sequence[CaseCount]) -> float:
    """Return the chance of a split at least this uneven if the two sides were the same (two-sided).

    Given the passes of a case, every way to deal them to the two sides is equally likely; the cases add up.
    """
    distribution = [1.0]
    for count in counts:
        distribution = _convolve(distribution, _splits(count.runs, count.baseline + count.candidate))
    observed = sum(count.candidate - _fewest(count) for count in counts)
    return min(1.0, 2 * min(math.fsum(distribution[: observed + 1]), math.fsum(distribution[observed:])))


def difference(counts: Sequence[CaseCount], error_rate: float) -> Range:
    """Return candidate minus baseline pass rate, with its interval."""
    total = sum(count.runs for count in counts)
    value = sum(count.candidate - count.baseline for count in counts) / total
    spread = math.sqrt(math.fsum((count.runs / total) ** 2 * _noise(count) / count.runs for count in counts))
    reach = _deviations(error_rate) * spread
    return Range(value, max(-1.0, value - reach), min(1.0, value + reach))


def repetitions_needed(counts: Sequence[CaseCount], smallest: float, error_rate: float) -> int:
    """Return the runs per case and side that usually show a difference of `smallest`, given the noise seen."""
    noise = fmean(_noise(count) for count in counts)
    reach = _deviations(error_rate) + NormalDist().inv_cdf(POWER)
    return math.ceil(reach**2 * noise / (len(counts) * smallest**2))


def mean_difference(pairs: Sequence[tuple[float, float]], error_rate: float) -> Range | None:
    """Return the mean of candidate minus baseline over paired runs, with its interval; one pair has none."""
    differences = [candidate - baseline for baseline, candidate in pairs]
    if len(differences) < 2:
        return None
    # LIMIT: a normal interval is too narrow below about ten pairs; lift it if a verdict ever depends on it.
    value = fmean(differences)
    reach = _deviations(error_rate) * math.sqrt(variance(differences) / len(differences))
    return Range(value, value - reach, value + reach)


def _deviations(error_rate: float) -> float:
    return NormalDist().inv_cdf(1 - error_rate / 2)


def _noise(count: CaseCount) -> float:
    """Variance of one run of each side. One imagined pass and failure keep "always passed" from meaning certain."""
    rates = [(passes + 1) / (count.runs + 2) for passes in (count.baseline, count.candidate)]
    return sum(rate * (1 - rate) for rate in rates)


def _fewest(count: CaseCount) -> int:
    return max(0, count.baseline + count.candidate - count.runs)


def _splits(runs: int, passes: int) -> list[float]:
    """Chance of each number of passes on one side, from the fewest possible to the most."""
    total = math.comb(2 * runs, passes)
    possible = range(max(0, passes - runs), min(runs, passes) + 1)
    return [math.comb(runs, own) * math.comb(runs, passes - own) / total for own in possible]


def _convolve(left: Sequence[float], right: Sequence[float]) -> list[float]:
    result = [0.0] * (len(left) + len(right) - 1)
    for shift, weight in enumerate(right):
        for index, value in enumerate(left):
            result[index + shift] += value * weight
    return result
