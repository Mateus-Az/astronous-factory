"""Turns checks into the text people and other programs read: one line per problem."""

import json

from astronous.quality.precheck.model import Check, State, Verdict

_MAX_SUMMARY_LINES = 50


def problem_lines(checks: tuple[Check, ...], state: State) -> list[str]:
    """One `rule: path:line: detail` line per item of every check in `state`."""
    return [
        f"{check.rule}: {item.location()}: {item.detail}"
        for check in checks
        if check.state is state
        for item in check.items
    ]


def summarize(checks: tuple[Check, ...]) -> str:
    """The reasons the change was rejected, or `ok`; warnings are only counted."""
    rejected = problem_lines(checks, State.REJECTED)
    if rejected:
        extra = len(rejected) - _MAX_SUMMARY_LINES
        shown = rejected[:_MAX_SUMMARY_LINES] + ([f"... and {extra} more"] if extra > 0 else [])
        return "\n".join(shown)
    warnings = len(problem_lines(checks, State.WARNING))
    return f"ok ({warnings} warning(s))" if warnings else "ok"


def render_json(verdict: Verdict) -> str:
    return json.dumps(verdict.to_dict(), ensure_ascii=False, indent=2, sort_keys=True)


def render_lines(verdict: Verdict) -> str:
    warnings = [f"warning {line}" for line in problem_lines(verdict.checks, State.WARNING)]
    body = (
        [verdict.summary]
        if verdict.outcome.value == "error"
        else problem_lines(verdict.checks, State.REJECTED)
    )
    return "\n".join([*body, *warnings, f"verdict: {verdict.outcome.value}"])
