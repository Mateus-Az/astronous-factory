"""Looks at what a request changed before its gate runs a step, so an obvious defect costs seconds and no build.

The rules belong to `quality.precheck`. Secrets are not looked for here: a builder's commits are searched before they
leave its machine.
"""

from dataclasses import replace
from pathlib import Path
from typing import Any

from astronous.common.errors import AdapterError
from astronous.quality.precheck import Outcome, Request, build_config, run
from astronous.quality.precheck.model import State, Verdict
from astronous.worker.context import JobContext

_MAX_ITEMS = 20


class RefusedError(AdapterError):
    """The change breaks a rule that blocks. `report` says which ones, with file and line."""

    def __init__(self, reason: str, report: dict[str, Any]) -> None:
        super().__init__(reason)
        self.report = report


def look(context: JobContext, tree: Path) -> dict[str, Any]:
    """Return what the rules of the project found in the change, or nothing when the factory declares none.

    Raises:
        RefusedError: A rule rejects the change.
        AdapterError: The check itself could not run.
    """
    job = context.job
    if job.precheck is None:
        return {}
    base = job.place.expected_base
    context.repository.require([base])
    areas = tuple(str(area) for area in job.input.get("areas") or ())
    verdict = run(Request(str(tree), base, areas=areas), build_config(job.precheck), context.tools.clock)
    if verdict.outcome is Outcome.ERROR:
        raise AdapterError(f"the precheck could not run: {verdict.summary}")
    report = _report(verdict)
    if verdict.outcome is Outcome.REJECTED:
        raise RefusedError("precheck, before any step ran:\n" + "\n".join(_refusals(verdict)), report)
    return report


def _refusals(verdict: Verdict) -> list[str]:
    items = [
        f"{item.location()} {item.detail} [{check.rule}]"
        for check in verdict.checks
        if check.state is State.REJECTED
        for item in check.items
    ]
    hidden = len(items) - _MAX_ITEMS
    return [*items[:_MAX_ITEMS], *([f"and {hidden} more"] if hidden > 0 else [])]


def _report(verdict: Verdict) -> dict[str, Any]:
    """Keep the rules that found something, each with its first items, because a person reads this."""
    found = [check for check in verdict.checks if check.items]
    return {
        "verdict": verdict.outcome.value,
        "summary": verdict.summary,
        "checks": [replace(check, items=check.items[:_MAX_ITEMS]).to_dict() for check in found],
        **({"required_tests": list(verdict.required_tests)} if verdict.required_tests else {}),
    }
