"""Validates a verdict against the contract of its role: strict about what is wrong, loud about all of it.

Each contract returns every error found, not the first, so an agent fixes its answer in one retry.
"""

import re
from dataclasses import dataclass
from typing import Any

from astronous.quality.roles.config import Role, RolesConfig
from astronous.quality.roles.extract import extract_verdict
from astronous.quality.roles.fields import Errors, choice, clean, line_number, questions, records, sequence
from astronous.quality.roles.vocabulary import (
    ANCHOR_KINDS,
    AXES,
    BLOCKERS,
    EXIT_CODES,
    INVALID_EXIT_CODE,
    MIN_SHA_LENGTH,
    OBSERVATION_KINDS,
    REACHES,
    SEVERITIES,
    VERDICTS,
)

_NOT_HEX = re.compile(r"[^0-9a-f]")


@dataclass(frozen=True)
class Expectations:
    """What the caller knows and the verdict must agree with."""

    image_count: int | None = None
    tip_sha: str = ""
    required_scenes: tuple[str, ...] = ()
    contested_count: int = 0
    """Findings the builder contested; a reviewer answers each by its number."""


@dataclass(frozen=True)
class Validation:
    valid: bool
    errors: tuple[str, ...]
    exit_code: int
    normalized: dict[str, Any] | None


def validate_output(
    config: RolesConfig, role_name: str, raw: str, expectations: Expectations | None = None
) -> Validation:
    """Extract the verdict from `raw` and validate it for the role.

    Exit codes: 0 approve or ready, 1 changes, escalate or blocked, 3 doubt or invalid.
    """
    role = config.role(role_name)
    expectations = expectations or Expectations()
    data = extract_verdict(raw)
    if data is None:
        return Validation(False, ("no JSON object with a verdict key",), INVALID_EXIT_CODE, None)
    errors: Errors = []
    normalized = _CONTRACTS[role.contract](role, config, data, expectations, errors)
    _check_sha(normalized, data, expectations.tip_sha, errors)
    if errors:
        return Validation(False, tuple(errors), INVALID_EXIT_CODE, None)
    return Validation(True, (), EXIT_CODES[normalized["verdict"]], normalized)


def _head(role: Role, data: dict[str, Any], errors: Errors) -> dict[str, Any]:
    verdict = choice(clean(data.get("verdict")), VERDICTS[role.contract], "verdict", errors)
    summary = clean(data.get("summary"))
    if not summary:
        errors.append("missing summary")
    return {"verdict": verdict, "summary": summary}


def _check_sha(normalized: dict[str, Any], data: dict[str, Any], tip_sha: str, errors: Errors) -> None:
    reviewed = clean(data.get("reviewed_sha")).lower()
    if reviewed:
        normalized["commit"] = tip_sha.lower() or reviewed
    if not tip_sha:
        return
    tip = tip_sha.lower()
    unusable = len(reviewed) < MIN_SHA_LENGTH or _NOT_HEX.search(reviewed) is not None
    if unusable or not (tip.startswith(reviewed) or reviewed.startswith(tip)):
        errors.append(f"verdict of an old sha or without reviewed_sha (current tip {tip[:12]})")


# --- builder -----------------------------------------------------------------------------------


def _builder(
    role: Role, config: RolesConfig, data: dict[str, Any], expect: Expectations, errors: Errors
) -> dict[str, Any]:
    result = _head(role, data, errors)
    result["criteria_met"] = records(data, "criteria_met", ("criterion", "evidence"), errors)
    result["test_proofs"] = records(data, "test_proofs", ("target", "test", "result"), errors)
    result["risks"] = [clean(risk) for risk in sequence(data, "risks", errors) if clean(risk)]
    result["questions"] = questions(data, "questions", errors)
    result["contested"] = records(data, "contested", ("finding", "proof"), errors)
    if result["verdict"] == "READY" and not result["criteria_met"]:
        errors.append("READY needs criteria_met")
    if result["verdict"] == "BLOCKED" and not result["questions"]:
        errors.append("BLOCKED needs questions")
    if result["verdict"] == "BLOCKED":
        _blockers(result["questions"], errors)
    return result


def _blockers(asked: list[dict[str, Any]], errors: Errors) -> None:
    for number, question in enumerate(asked, 1):
        question["blocker"] = clean(question.get("blocker"))
        if question["blocker"] not in BLOCKERS:
            errors.append(
                f"questions[{number}]: blocker must be {'|'.join(BLOCKERS)}; name the one that stops you, or if "
                "none fits, decide it yourself, record the decision in summary and answer READY"
            )


# --- plan --------------------------------------------------------------------------------------


def _plan(
    role: Role, config: RolesConfig, data: dict[str, Any], expect: Expectations, errors: Errors
) -> dict[str, Any]:
    """Check the form only; whoever opens the slices checks them against the rules of the factory."""
    result = _head(role, data, errors)
    result["slices"] = records(data, "slices", ("title", "text"), errors)
    if (result["verdict"] == "SPLIT") != (len(result["slices"]) > 1):
        errors.append("SPLIT needs at least two slices and WHOLE has none")
    return result


# --- approver ----------------------------------------------------------------------------------


def _approver(
    role: Role, config: RolesConfig, data: dict[str, Any], expect: Expectations, errors: Errors
) -> dict[str, Any]:
    result = _head(role, data, errors)
    result["reason"] = clean(data.get("reason"))
    checked = records(data, "criteria_checked", ("criterion", "proof"), errors)
    result["criteria_checked"] = checked
    result["for_coordinator"] = questions(data, "for_coordinator", errors)
    if any(not isinstance(item.get("met"), bool) for item in checked):
        errors.append("criteria_checked[].met must be true or false")
    if result["verdict"] == "APPROVE":
        _approve_rules(result, errors)
    if result["verdict"] == "ESCALATE":
        _escalate_rules(result, errors)
    return result


def _approve_rules(result: dict[str, Any], errors: Errors) -> None:
    if not result["criteria_checked"]:
        errors.append("APPROVE needs criteria_checked")
    if any(item.get("met") is not True for item in result["criteria_checked"]):
        errors.append("APPROVE with an unmet criterion: use ESCALATE")
    if result["for_coordinator"]:
        errors.append("APPROVE with an open question for the coordinator: use ESCALATE")


def _escalate_rules(result: dict[str, Any], errors: Errors) -> None:
    if not result["for_coordinator"]:
        errors.append("ESCALATE needs for_coordinator")
    if not result["reason"]:
        errors.append("ESCALATE needs reason")


# --- review ------------------------------------------------------------------------------------


def _review(
    role: Role, config: RolesConfig, data: dict[str, Any], expect: Expectations, errors: Errors
) -> dict[str, Any]:
    result = _head(role, data, errors)
    findings, blocking = _findings(data, role, config.limits.max_findings, errors)
    result["findings"] = findings
    result["observations"] = _observations(data, errors)
    if result["verdict"] == "APPROVE" and blocking:
        errors.append("APPROVE with a high finding of default reach or a false delivery: this needs CHANGES")
    if result["verdict"] == "CHANGES" and not blocking:
        errors.append(
            "CHANGES needs a high finding of default reach or false_delivery true; the rest rides with APPROVE"
        )
    if expect.contested_count:
        _contested_answers(result, data, expect.contested_count, errors)
    if role.images:
        _images(result, data, expect, errors)
    return result


def _contested_answers(result: dict[str, Any], data: dict[str, Any], count: int, errors: Errors) -> None:
    answers = records(data, "contested_answers", ("reason",), errors)
    result["contested_answers"] = answers
    numbers = [str(answer.get("number")) for answer in answers]
    if sorted(numbers) != sorted(str(number) for number in range(1, count + 1)):
        errors.append(f"contested_answers must answer each contested finding, 1 to {count}, once by number")
    if any(not isinstance(answer.get("accepted"), bool) for answer in answers):
        errors.append("contested_answers[].accepted must be true or false")
    if result["verdict"] == "APPROVE" and any(answer.get("accepted") is False for answer in answers):
        errors.append(
            "APPROVE with a refused contest: the finding stays open, so answer CHANGES with it in findings; "
            "if it does not hold the work, accept it and add an observation"
        )


def _findings(
    data: dict[str, Any], role: Role, maximum: int, errors: Errors
) -> tuple[list[dict[str, Any]], bool]:
    raw = sequence(data, "findings", errors)
    if len(raw) > maximum:
        errors.append(f"at most {maximum} findings")
    findings, blocking = [], False
    for number, item in enumerate(raw[:maximum], 1):
        if not isinstance(item, dict):
            errors.append(f"findings[{number}] must be an object")
            continue
        finding = _finding(item, f"findings[{number}]", role.images, errors)
        blocking = blocking or _is_blocking(finding)
        findings.append(finding)
    return findings, blocking


def _is_blocking(finding: dict[str, Any]) -> bool:
    high_and_default = finding["severity"] == "high" and finding["reach"] == "default"
    return bool(finding["false_delivery"]) or high_and_default


def _finding(item: dict[str, Any], where: str, allow_zero_line: bool, errors: Errors) -> dict[str, Any]:
    names = ("severity", "reach", "axis", "file", "problem", "fix", "anchor_kind", "anchor")
    finding: dict[str, Any] = {name: clean(item.get(name)) for name in names}
    choice(finding["severity"], SEVERITIES, f"{where}: severity", errors)
    choice(finding["reach"], REACHES, f"{where}: reach", errors)
    choice(finding["anchor_kind"], ANCHOR_KINDS, f"{where}: anchor_kind", errors)
    if finding["axis"]:
        choice(finding["axis"], AXES, f"{where}: axis", errors)
    for name in ("file", "problem", "fix", "anchor"):
        if not finding[name]:
            suffix = " (an anchor is required)" if name == "anchor" else ""
            errors.append(f"{where}: missing {name}{suffix}")
    finding["line"] = line_number(item.get("line"), allow_zero_line, where, errors)
    finding["false_delivery"] = item.get("false_delivery") is True
    if item.get("false_delivery") is not None and not isinstance(item["false_delivery"], bool):
        errors.append(f"{where}: false_delivery must be a boolean")
    return finding


def _observations(data: dict[str, Any], errors: Errors) -> list[dict[str, Any]]:
    result = []
    for number, item in enumerate(sequence(data, "observations", errors), 1):
        where = f"observations[{number}]"
        item = item if isinstance(item, dict) else {}
        kind, file, text = clean(item.get("kind")), clean(item.get("file")), clean(item.get("text"))
        choice(kind, OBSERVATION_KINDS, f"{where}: kind", errors)
        if not text:
            errors.append(f"{where}: missing text")
        given = item.get("line") not in (None, "")
        line = line_number(item.get("line"), True, where, errors) if given else 0
        if kind == "preexisting" and not (file and line >= 1):
            errors.append(f"{where}: preexisting needs file and line")
        result.append({"kind": kind, "file": file, "line": line, "text": text})
    return result


def _images(result: dict[str, Any], data: dict[str, Any], expect: Expectations, errors: Errors) -> None:
    fields = ("file", "seen", "task_defect", "other_defect", "delivery_proof")
    images = records(data, "images", fields, errors)
    result["images"] = images
    files = {image["file"] for image in images}
    if expect.image_count == 0:
        if result["verdict"] != "DOUBT":
            errors.append("with no image in the input only DOUBT fits")
    elif not images:
        errors.append("the image role needs the images list")
    elif expect.image_count and len(files) < expect.image_count:
        errors.append(f"images covers fewer than the {expect.image_count} in the input")
    missing = [
        scene for scene in expect.required_scenes if not any(scene.lower() in name.lower() for name in files)
    ]
    if result["verdict"] == "APPROVE" and missing:
        errors.append(
            f"APPROVE without an image of the required scenes {missing} (scene name in the path): use DOUBT"
        )


_CONTRACTS = {"review": _review, "builder": _builder, "approver": _approver, "plan": _plan}
