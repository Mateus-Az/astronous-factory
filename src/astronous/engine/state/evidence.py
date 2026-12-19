"""Decides whether a file proves that a stage passed. Does not read the file or judge the work."""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from astronous.common.errors import StateError
from astronous.engine.state.model import Request
from astronous.engine.state.settings import Settings


@dataclass(frozen=True)
class Evidence:
    name: str
    written_at: float
    text: str


def require_current(evidence: Evidence, request: Request) -> None:
    """Refuse a file older than the stage, or than the last recovery: it may be a leftover or half written."""
    if evidence.written_at < request.evidence_after:
        raise StateError(f"{evidence.name} is older than this stage or its last recovery; produce it again")


def require_accepted_verdict(
    settings: Settings, request: Request, evidence: Evidence, reason: str = ""
) -> None:
    """Refuse a verdict that is malformed, about other work, or not favorable.

    It names the work: `commit` for one request, or `commits`, a mapping of request id to commit, for a batch.
    It answers with `passed`, `verdict` or both, and a file that contradicts itself does not pass.
    `round` is optional, since the commit already names the work, but a wrong one is refused.
    """
    verdict = _parse(evidence)
    _require_same_work(request, evidence.name, verdict)
    _require_favorable(settings, evidence.name, verdict, reason)


def _parse(evidence: Evidence) -> Mapping[str, Any]:
    try:
        verdict = json.loads(evidence.text)
    except (ValueError, RecursionError) as error:
        raise StateError(f"{evidence.name} is not a JSON verdict ({error}); was it cut short?") from error
    if not isinstance(verdict, dict):
        raise StateError(f"{evidence.name} is not a JSON verdict: it must be an object")
    return verdict


def _require_same_work(request: Request, name: str, verdict: Mapping[str, Any]) -> None:
    if isinstance(verdict.get("commits"), dict):
        commit = verdict["commits"].get(request.id)
    else:
        commit = verdict.get("commit")
        # `True == 1` in Python, and a flag is not a round.
        if "round" in verdict and (type(verdict["round"]) is not int or verdict["round"] != request.round):
            raise StateError(
                f"{name} is about round {verdict['round']}; {request.id} is in round {request.round}"
            )
    if not commit or commit != request.branch.commit:
        raise StateError(
            f"{name} is about commit {commit}; the current one is {request.branch.commit or 'none'}"
        )


def _require_favorable(settings: Settings, name: str, verdict: Mapping[str, Any], reason: str) -> None:
    if "passed" not in verdict and "verdict" not in verdict:
        raise StateError(f"{name} has neither `passed` nor `verdict`")
    if verdict.get("passed", True) is not True:
        raise StateError(f"{name} says the check did not pass")
    if "verdict" not in verdict:
        return
    if not isinstance(verdict["verdict"], str):
        raise StateError(f"{name} has a `verdict` that is not text")
    if verdict["verdict"] in settings.accepted_verdicts:
        return
    if verdict["verdict"] not in settings.accepted_with_reason:
        raise StateError(f"{name} has the verdict {verdict['verdict']}, which does not allow this move")
    if not reason:
        raise StateError(f"{name} has the verdict {verdict['verdict']}; give a reason to accept it")
