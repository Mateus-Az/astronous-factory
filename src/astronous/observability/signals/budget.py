"""Performance budgets. A measurement breaks a budget only when it is beyond what noise explains."""

import statistics
from collections.abc import Sequence
from dataclasses import dataclass

from astronous.observability.signals.model import Fact

MAD_TO_SIGMA = 1.4826
BASELINE_LENGTH = 30
_MIN_BASELINE = 3


@dataclass(frozen=True)
class Budget:
    """`limit` is the worst accepted value. `direction` is `max` when lower is better (time) or `min` (throughput)."""

    metric: str
    limit: float
    direction: str
    unit: str
    noise_sigmas: float
    min_noise_ratio: float
    regression_ratio: float


@dataclass(frozen=True)
class Verdict:
    status: str
    value: float
    reference: float
    margin: float


def evaluate(budget: Budget, samples: Sequence[float], baseline: Sequence[float]) -> Verdict:
    """Compare the median of `samples` with the limit and with the baseline, allowing for noise.

    Status is `over` (beyond the limit by more than the noise), `regressed` (worse than the baseline by more than the
    noise and `regression_ratio`), `borderline` (past the limit but within the noise) or `ok`.
    """
    value = statistics.median(samples)
    margin = _margin(budget, list(baseline) + list(samples))
    sign = 1.0 if budget.direction == "max" else -1.0
    if sign * (value - budget.limit) > margin:
        return Verdict("over", value, budget.limit, margin)
    if len(baseline) >= _MIN_BASELINE:
        center = statistics.median(baseline)
        worse = sign * (value - center)
        if worse > max(margin, abs(center) * budget.regression_ratio):
            return Verdict("regressed", value, center, margin)
    if sign * (value - budget.limit) > 0:
        return Verdict("borderline", value, budget.limit, margin)
    return Verdict("ok", value, budget.limit, margin)


def next_baseline(baseline: Sequence[float], verdict: Verdict) -> tuple[float, ...]:
    """Only a good value joins the baseline, so a slow drift cannot teach the budget that slow is normal."""
    if verdict.status != "ok":
        return tuple(baseline)
    return (*baseline, verdict.value)[-BASELINE_LENGTH:]


def verdict_fact(budget: Budget, verdict: Verdict, project: str, now: float) -> Fact | None:
    """Return the fact for a verdict: a problem, a resolution, or nothing while the value is within noise."""
    if verdict.status == "borderline":
        return None
    resolved = verdict.status == "ok"
    title = f"{budget.metric} is {verdict.status}"
    detail = (
        f"Median {verdict.value:.4g} {budget.unit}; {'limit' if verdict.status == 'over' else 'reference'} "
        f"{verdict.reference:.4g} {budget.unit}; noise margin {verdict.margin:.4g}."
    )
    severity = "high" if verdict.status == "over" else "medium"
    return Fact(project, "budget", budget.metric, title, detail, severity, now, 1, resolved)


def _margin(budget: Budget, values: Sequence[float]) -> float:
    floor = abs(budget.limit) * budget.min_noise_ratio
    if len(values) < _MIN_BASELINE:
        return floor
    center = statistics.median(values)
    spread = statistics.median(abs(value - center) for value in values) * MAD_TO_SIGMA
    return max(floor, spread * budget.noise_sigmas)
