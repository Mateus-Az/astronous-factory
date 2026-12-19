"""Turns a reviewer's raw output into findings, and refuses the ones without proof before anything runs."""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from astronous.quality.findings.errors import FindingError, ProofError
from astronous.quality.findings.model import Finding, Review
from astronous.quality.findings.proof import read_proof
from astronous.quality.roles import Expectations, RolesConfig, validate_output
from astronous.quality.roles.extract import extract_verdict
from astronous.quality.roles.vocabulary import ANCHOR_KINDS

_NAMES = (
    "severity",
    "reach",
    "axis",
    "file",
    "line",
    "problem",
    "fix",
    "anchor_kind",
    "anchor",
    "false_delivery",
)
_NO_PROOF = "none"


@dataclass(frozen=True)
class Reading:
    review: Review
    verdict: str
    findings: tuple[Finding, ...]
    refused: tuple[tuple[Finding, str], ...]


def read_review(review: Review, roles: RolesConfig, commit: str) -> Reading:
    """Validate one output against the contract of its role and split its findings by having a proof.

    Raises:
        FindingError: The output breaks the contract for a reason other than a missing proof.
    """
    if roles.role(review.role).contract != "review":
        raise FindingError(f"{review.role} is not a review role")
    data = extract_verdict(review.raw)
    if data is None:
        raise FindingError(f"{_name(review)} gave no verdict; ask it again")
    given = data.get("findings")
    raw_findings = given if isinstance(given, list) else []
    data["findings"] = [_with_placeholder(item) for item in raw_findings] if raw_findings else given
    validation = validate_output(roles, review.role, json.dumps(data), Expectations(tip_sha=commit))
    if validation.normalized is None:
        raise FindingError(f"{_name(review)} gave an invalid verdict: {'; '.join(validation.errors[:5])}")
    findings = [
        _finding(review, normalized, raw)
        for normalized, raw in zip(validation.normalized["findings"], raw_findings, strict=True)
    ]
    return _split(review, validation.normalized["verdict"], findings)


def _split(review: Review, verdict: str, findings: Sequence[Finding]) -> Reading:
    proven, refused = [], []
    for finding in findings:
        try:
            read_proof(finding)
        except ProofError as error:
            refused.append((finding, str(error)))
        else:
            proven.append(finding)
    return Reading(review, verdict, tuple(proven), tuple(refused))


def _with_placeholder(item: Any) -> Any:
    """Let one finding without proof be refused alone; the contract would throw the whole review away."""
    if not isinstance(item, dict) or _has_anchor(item):
        return item
    return item | {"anchor_kind": ANCHOR_KINDS[0], "anchor": _NO_PROOF}


def _has_anchor(item: dict[str, Any]) -> bool:
    return item.get("anchor_kind") in ANCHOR_KINDS and bool(str(item.get("anchor") or "").strip())


def _finding(review: Review, normalized: dict[str, Any], raw: dict[str, Any]) -> Finding:
    values = {name: normalized[name] for name in _NAMES}
    # A reviewer on Windows may write `src\a.py`, while Git names it `src/a.py`.
    values["file"] = str(values["file"] or "").replace("\\", "/")
    if not _has_anchor(raw):
        values |= {"anchor_kind": "", "anchor": ""}
    reached_from = str(raw.get("reached_from") or "").replace("\\", "/")
    return Finding(reviewer=review.role, provider=review.provider, reached_from=reached_from, **values)


def _name(review: Review) -> str:
    return f"reviewer {review.role} of {review.provider}"
