"""Turns stored runs into an honest verdict. Pure: the same runs give the same comparison in any order."""

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from enum import StrEnum
from statistics import fmean
from typing import Any

from astronous.quality.evaluation.model import Ending, RunResult
from astronous.quality.evaluation.statistics import (
    CaseCount,
    Range,
    difference,
    error_rate_for_look,
    exact_p_value,
    mean_difference,
    repetitions_needed,
)


class Verdict(StrEnum):
    BETTER = "better"
    WORSE = "worse"
    SAME = "same"
    """Any difference is smaller than the smallest one that matters."""
    NOT_ENOUGH_DATA = "not_enough_data"


@dataclass(frozen=True)
class Rules:
    error_rate: float
    smallest_difference: float
    look: int = 1
    count_judge: bool = False


@dataclass(frozen=True)
class SideSummary:
    passed: int
    crashed: int
    timed_out: int
    cost_per_run: float
    cost_per_pass: float | None
    seconds_per_run: float
    unreported_costs: int


@dataclass(frozen=True)
class CaseSummary:
    name: str
    runs: int
    baseline_passed: int
    candidate_passed: int
    candidate_failures: Mapping[str, int]
    """How often each check failed for the candidate, most frequent first."""


@dataclass(frozen=True)
class Comparison:
    verdict: Verdict
    reason: str
    pairs: int
    look: int
    p_value: float | None
    pass_rate_change: Range | None
    cost_change: Range | None
    seconds_change: Range | None
    more_runs: int
    more_cost: float
    more_seconds: float
    """Agent time added up, before dividing it among parallel runs."""
    baseline: SideSummary | None
    candidate: SideSummary | None
    cases: tuple[CaseSummary, ...]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


Pair = tuple[RunResult, RunResult]


def pair_runs(baseline: Iterable[RunResult], candidate: Iterable[RunResult]) -> list[Pair]:
    """Match runs by case and repetition, in order; a run without its partner is left out."""
    others = {(run.case, run.repetition): run for run in candidate}
    found = [
        (run, others[run.case, run.repetition]) for run in baseline if (run.case, run.repetition) in others
    ]
    return sorted(found, key=lambda pair: (pair[0].case, pair[0].repetition))


def compare(pairs: Sequence[Pair], case_count: int, rules: Rules) -> Comparison:
    """Compare two sides on complete pairs.

    Args:
        pairs: From `pair_runs`.
        case_count: Cases in the campaign, also those without a pair yet.
        rules: Limits of the verdict and how many times this comparison was read.
    """
    if not pairs:
        return _empty(case_count, rules)
    cases = _case_summaries(pairs, rules.count_judge)
    counts = [CaseCount(case.runs, case.baseline_passed, case.candidate_passed) for case in cases]
    error_rate = error_rate_for_look(rules.error_rate, rules.look)
    p_value, change = exact_p_value(counts), difference(counts, error_rate)
    sides = [_side([pair[index] for pair in pairs], rules.count_judge) for index in (0, 1)]
    verdict, reason = _verdict(p_value, change, error_rate, rules, sides, len(pairs))
    if verdict != Verdict.NOT_ENOUGH_DATA:
        more = 0
    else:
        next_rate = error_rate_for_look(rules.error_rate, rules.look + 1)
        more = _more_runs(counts, case_count, rules.smallest_difference, next_rate)
    return Comparison(
        verdict=verdict,
        reason=reason,
        pairs=len(pairs),
        look=rules.look,
        p_value=p_value,
        pass_rate_change=change,
        cost_change=mean_difference([(a.cost, b.cost) for a, b in pairs], rules.error_rate),
        seconds_change=mean_difference([(a.duration_s, b.duration_s) for a, b in pairs], rules.error_rate),
        more_runs=more,
        more_cost=more / 2 * sum(side.cost_per_run for side in sides),
        more_seconds=more / 2 * sum(side.seconds_per_run for side in sides),
        baseline=sides[0],
        candidate=sides[1],
        cases=tuple(cases),
    )


def _verdict(
    p_value: float, change: Range, error_rate: float, rules: Rules, sides: Sequence[SideSummary], pairs: int
) -> tuple[Verdict, str]:
    for name, side in zip(("baseline", "candidate"), sides, strict=True):
        if side.crashed == pairs:
            return Verdict.NOT_ENOUGH_DATA, f"every {name} run crashed; check its command before comparing"
    if p_value <= error_rate:
        verdict = Verdict.BETTER if change.value > 0 else Verdict.WORSE
        return verdict, f"chance alone gives a difference like this with probability {p_value:.2g}"
    limit = rules.smallest_difference
    if -limit <= change.low and change.high <= limit:
        return Verdict.SAME, f"any difference is smaller than {limit:.0%}"
    return Verdict.NOT_ENOUGH_DATA, (
        f"chance alone gives a difference like this with probability {p_value:.2g}; it must be at most {error_rate:.2g}"
    )


def _more_runs(counts: Sequence[CaseCount], case_count: int, smallest: float, error_rate: float) -> int:
    """Return runs of both sides to add. At least half as many again, or the next look would change nothing."""
    done = sum(count.runs for count in counts) / case_count
    needed = max(repetitions_needed(counts, smallest, error_rate), math.ceil(done * 1.5), 1)
    return math.ceil((needed - done) * case_count) * 2


def _empty(case_count: int, rules: Rules) -> Comparison:
    unknown = [CaseCount(0, 0, 0)] * case_count
    more = repetitions_needed(unknown, rules.smallest_difference, error_rate_for_look(rules.error_rate, 1))
    return Comparison(
        Verdict.NOT_ENOUGH_DATA, "no case has a finished run on both sides", 0, rules.look, None, None, None, None,
        more * case_count * 2, 0.0, 0.0, None, None, (),
    )  # fmt: skip


def _case_summaries(pairs: Sequence[Pair], count_judge: bool) -> list[CaseSummary]:
    grouped: dict[str, list[Pair]] = {}
    for pair in pairs:
        grouped.setdefault(pair[0].case, []).append(pair)
    return [
        CaseSummary(
            name=name,
            runs=len(members),
            baseline_passed=sum(before.passed(count_judge=count_judge) for before, _ in members),
            candidate_passed=sum(after.passed(count_judge=count_judge) for _, after in members),
            candidate_failures=_failures(after for _, after in members),
        )
        for name, members in sorted(grouped.items())
    ]


def _failures(runs: Iterable[RunResult]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for run in runs:
        failed = [check.name for check in run.checks if not check.passed]
        for name in failed if run.ending == Ending.FINISHED else [run.ending]:
            counts[name] = counts.get(name, 0) + 1
    return dict(sorted(counts.items(), key=lambda item: (-item[1], item[0])))


def _side(runs: Sequence[RunResult], count_judge: bool) -> SideSummary:
    passed = sum(run.passed(count_judge=count_judge) for run in runs)
    cost = math.fsum(run.cost for run in runs)
    return SideSummary(
        passed=passed,
        crashed=sum(run.ending == Ending.CRASHED for run in runs),
        timed_out=sum(run.ending == Ending.TIMED_OUT for run in runs),
        cost_per_run=cost / len(runs),
        cost_per_pass=cost / passed if passed else None,
        seconds_per_run=fmean(run.duration_s for run in runs),
        unreported_costs=sum(not run.cost_reported for run in runs),
    )
