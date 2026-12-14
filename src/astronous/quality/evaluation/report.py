"""Writes a comparison for a person: the verdict first, then why, then what it costs to know more."""

from collections.abc import Sequence

from astronous.quality.evaluation.campaign import Campaign, End, Outcome
from astronous.quality.evaluation.comparison import CaseSummary, Comparison, SideSummary, Verdict
from astronous.quality.evaluation.judge import Agreement
from astronous.quality.evaluation.statistics import Range

_HEADLINES = {
    Verdict.BETTER: "BETTER: the candidate passes more cases than the baseline",
    Verdict.WORSE: "WORSE: the candidate passes fewer cases than the baseline",
    Verdict.SAME: "SAME: no difference that matters on these cases",
    Verdict.NOT_ENOUGH_DATA: "NOT ENOUGH DATA: do not decide from this",
}
_ENDS = {
    End.COST_LIMIT: "stopped at the cost limit; raise cost_limit and run again to continue",
    End.UNAVAILABLE: "stopped because the agent was unavailable; run again to continue",
}


def render(
    campaign: Campaign, comparison: Comparison, agreement: Agreement | None, outcome: Outcome | None
) -> str:
    """Return the report as Markdown that also reads well in a terminal."""
    lines = [f"# {campaign.name}", "", f"**{_HEADLINES[comparison.verdict]}** ({comparison.reason})", ""]
    if outcome and outcome.end in _ENDS:
        lines += [f"The campaign {_ENDS[outcome.end]}. Runs missing: {outcome.missing_runs}.", ""]
    lines += _needed(comparison)
    if comparison.baseline and comparison.candidate:
        lines += _sides(comparison, comparison.baseline, comparison.candidate)
        lines += _cases(comparison.cases)
    lines += _notes(campaign, comparison, agreement, outcome)
    return "\n".join(lines).rstrip() + "\n"


def _needed(comparison: Comparison) -> list[str]:
    if not comparison.more_runs:
        return []
    line = f"To see a difference that matters, add about {comparison.more_runs} runs"
    if comparison.pairs:
        line += (
            f" (about {comparison.more_cost:.2f} in cost and {_time(comparison.more_seconds)} of agent time)"
        )
    return [line + ".", ""]


def _sides(comparison: Comparison, baseline: SideSummary, candidate: SideSummary) -> list[str]:
    pairs = comparison.pairs
    return [
        "| | baseline | candidate | change |",
        "|---|---|---|---|",
        f"| passed | {baseline.passed}/{pairs} | {candidate.passed}/{pairs} "
        f"| {_range(comparison.pass_rate_change, 100, ' points')} |",
        f"| cost per run | {baseline.cost_per_run:.4f} | {candidate.cost_per_run:.4f} "
        f"| {_range(comparison.cost_change, 1, '')} |",
        f"| cost per pass | {_cost(baseline.cost_per_pass)} | {_cost(candidate.cost_per_pass)} | |",
        f"| seconds per run | {baseline.seconds_per_run:.1f} | {candidate.seconds_per_run:.1f} "
        f"| {_range(comparison.seconds_change, 1, ' s')} |",
        f"| crashed, timed out | {baseline.crashed}, {baseline.timed_out} "
        f"| {candidate.crashed}, {candidate.timed_out} | |",
        "",
    ]


def _cases(cases: Sequence[CaseSummary]) -> list[str]:
    lines = ["| case | baseline | candidate | what the candidate failed |", "|---|---|---|---|"]
    for case in cases:
        failures = ", ".join(f"{name} ({count})" for name, count in case.candidate_failures.items())
        mark = " (fewer)" if case.candidate_passed < case.baseline_passed else ""
        lines.append(
            f"| {case.name} | {case.baseline_passed}/{case.runs} | {case.candidate_passed}/{case.runs}{mark} | {failures} |"
        )
    return [*lines, ""]


def _notes(
    campaign: Campaign, comparison: Comparison, agreement: Agreement | None, outcome: Outcome | None
) -> list[str]:
    notes = [
        f"baseline {campaign.baseline.fingerprint[:16]}, candidate {campaign.candidate.fingerprint[:16]}",
        f"the verdict is about these {len(campaign.cases)} cases, not about work they do not represent",
    ]
    if comparison.look > 1:
        notes.append(f"read {comparison.look} times with new data, so the proof asked for is stricter")
    if outcome:
        notes.append(
            f"{outcome.new_runs} new runs; the campaign has used {outcome.spent:.2f} of {campaign.cost_limit:.2f}"
        )
    unreported = sum(side.unreported_costs for side in (comparison.baseline, comparison.candidate) if side)
    if unreported:
        notes.append(f"{unreported} runs reported no cost and were charged the limit per run; set cost_field")
    if agreement:
        state = "counted" if agreement.trusted else "shown but not counted"
        notes.append(
            f"judge: {state}; {agreement.labels} labels by people, agreement {agreement.share:.0%}, kappa {agreement.kappa:.2f}"
        )
    return [f"- {note}" for note in notes]


def _range(value: Range | None, scale: float, unit: str) -> str:
    if value is None:
        return "unknown"
    precision = 0 if scale > 1 else 3
    middle, low, high = (
        f"{number * scale:+.{precision}f}" for number in (value.value, value.low, value.high)
    )
    return f"{middle}{unit} ({low} to {high})"


def _cost(value: float | None) -> str:
    return "never passed" if value is None else f"{value:.4f}"


def _time(seconds: float) -> str:
    return f"{seconds:.0f} s" if seconds < 120 else f"{seconds / 60:.0f} min"
