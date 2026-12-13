"""What the end of a job means: how it ended, and the facts it leaves. Pure; `jobs` stores the outcome.

A check that failed is a result, and a machine that failed is not. Mixing them would send good work to rework.
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from astronous.coordinator.errors import invalid
from astronous.coordinator.slices import PLAN_RESULT, PLANNER, describe_slices, read_slices
from astronous.engine.facts import JsonValue

OK = "ok"
EXIT = "exit"
INVALID = "invalid_output"
QUOTA = "quota"
LOGIN = "login"
CAUSES = frozenset(
    {OK, EXIT, "crash", INVALID, QUOTA, LOGIN, "silence", "timeout", "memory", "stopped", "launch"}
)
RESULT_FACTS = {"assemble": "assembly.result", "isolate": "isolation.result"}
"""Flow jobs whose fact has another name than `<job>.result`."""
VERDICTS = ("approve", "changes", "unsure")
ISOLATIONS = ("found", "base_broken", "inconclusive")
MAX_REASON = 4000
_COMMIT = re.compile(r"[0-9a-f]{40}([0-9a-f]{24})?")


@dataclass(frozen=True)
class EvidenceFile:
    name: str
    variant: str
    sha256: str
    size: int
    media_type: str = ""


@dataclass(frozen=True)
class Result:
    """What a worker says about one job."""

    key: str
    token: str
    cause: str
    commit: str = ""
    session: str = ""
    output: Mapping[str, Any] = field(default_factory=dict)
    evidence: tuple[EvidenceFile, ...] = ()
    not_before_s: float = 0.0
    raw: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Ending:
    status: str
    """`finished` or `failed`."""
    cause: str
    reason: str = ""
    facts: Mapping[str, tuple[JsonValue, str]] = field(default_factory=dict)
    """Name to value and reason."""
    commit: str = ""
    """The new commit of the subject, when the job made one."""
    files: tuple[str, ...] = ()
    """What the whole change of a delivery touches, as its worker saw it."""


def parse_result(data: Any) -> Result:
    """Read a result as it arrived.

    Raises:
        RefusalError: A field is missing or has the wrong form.
    """
    if not isinstance(data, Mapping) or not all(
        isinstance(data.get(name), str) for name in ("key", "token", "cause")
    ):
        raise invalid("a result needs the texts `key`, `token` and `cause`")
    if data["cause"] not in CAUSES:
        raise invalid(f"the cause {data['cause']!r} is not known", f"Use one of {', '.join(sorted(CAUSES))}")
    commit = data.get("commit") or ""
    if not isinstance(commit, str) or (commit and not _COMMIT.fullmatch(commit)):
        raise invalid("`commit` must be a full Git hash")
    output = data.get("output") or {}
    return Result(
        key=data["key"],
        token=data["token"],
        cause=data["cause"],
        commit=commit,
        session=str(data.get("session") or ""),
        output=output if isinstance(output, Mapping) else {},
        evidence=tuple(_parse_evidence(item) for item in data.get("evidence") or ()),
        not_before_s=_seconds(data.get("not_before_s")),
        raw=data,
    )


def read_ending(spec: Mapping[str, Any], result: Result) -> Ending:
    """Say how a job ended, from its specification and its result."""
    readers = {
        "agent": _read_agent,
        "command": _read_command,
        "assemble": _read_assembly,
        "isolate": _read_isolation,
    }
    reader = readers.get(spec["kind"])
    if result.cause == EXIT and reader in (_read_command, _read_assembly):
        return reader(spec, result)
    if result.cause != OK:
        return Ending("failed", result.cause, _reason(result) or result.cause)
    return reader(spec, result) if reader else Ending("finished", OK)


def _read_agent(spec: Mapping[str, Any], result: Result) -> Ending:
    if spec["job"] == PLANNER:
        return _read_plan(spec, result)
    return _read_review(spec, result) if spec["access"] == "read" else _read_delivery(spec, result)


def _read_plan(spec: Mapping[str, Any], result: Result) -> Ending:
    if result.output.get("verdict") == "whole":
        return Ending("finished", OK, "", {PLAN_RESULT: ("whole", "")})
    slices, errors = read_slices(spec["input"]["title"], result.output.get("slices"), spec.get("rules"))
    if errors:
        return _invalid("; ".join(errors)[:MAX_REASON])
    return Ending("finished", OK, "", {PLAN_RESULT: ("split", describe_slices(slices))})


def _read_delivery(spec: Mapping[str, Any], result: Result) -> Ending:
    if result.output.get("status") == "blocked":
        question = str(result.output.get("question") or "")[:MAX_REASON]
        if not question:
            return _invalid("the agent is blocked and asks nothing")
        return Ending("finished", OK, question, {"delivery.status": ("blocked", question)})
    if not result.commit:
        return _invalid("the agent delivered no commit")
    if result.commit == spec["workspace"]["start_commit"]:
        return _invalid("the delivered commit is the one the work started from")
    return Ending("finished", OK, "", {"delivery.status": ("delivered", "")}, result.commit, _files(result))


def _files(result: Result) -> tuple[str, ...]:
    found = result.output.get("files")
    return tuple(map(str, found)) if isinstance(found, list) else ()


def _read_review(spec: Mapping[str, Any], result: Result) -> Ending:
    verdict = result.output.get("verdict")
    if verdict not in VERDICTS:
        return _invalid(f"the verdict must be one of {', '.join(VERDICTS)}")
    reason = _describe_findings(result.output.get("findings"))
    if verdict == "changes" and not reason:
        return _invalid("a verdict that asks for changes needs findings")
    reason = "\n".join(filter(None, (reason, _refused_contests(result.output))))[:MAX_REASON]
    return Ending("finished", OK, reason, {f"verdict.{spec['item']}": (verdict, reason)})


def _refused_contests(output: Mapping[str, Any]) -> str:
    """Tell the builder why its contest was refused, so it does not repeat the same proof."""
    answers = output.get("contested_answers") or ()
    return "\n".join(f"contest refused: {item['reason']}" for item in answers if item["accepted"] is False)


def _read_command(spec: Mapping[str, Any], result: Result) -> Ending:
    missing = _missing_variants(spec, result.evidence)
    if result.cause == OK and missing:
        return _invalid(f"no evidence for {', '.join(missing)}")
    value = "passed" if result.cause == OK else "failed"
    reason = _reason(result)
    return Ending("finished", result.cause, reason, {result_fact(spec["job"]): (value, reason)})


def _read_assembly(spec: Mapping[str, Any], result: Result) -> Ending:
    if result.cause == EXIT:
        reason = _reason(result)
        return Ending("finished", EXIT, reason, {"assembly.result": ("failed", reason)})
    if not result.commit:
        return _invalid("the batch has no commit")
    return Ending("finished", OK, "", {"assembly.result": ("passed", "")}, result.commit)


def _read_isolation(spec: Mapping[str, Any], result: Result) -> Ending:
    value = result.output.get("result")
    members = {member["id"] for member in spec["members"]}
    culprits = [str(item) for item in result.output.get("culprits") or ()]
    if value not in ISOLATIONS:
        return _invalid(f"the isolation must end in one of {', '.join(ISOLATIONS)}")
    if not set(culprits) <= members or bool(culprits) != (value == "found"):
        return _invalid("the culprits must be members of the batch, and only `found` names any")
    reason = _reason(result)
    facts: dict[str, tuple[JsonValue, str]] = {
        "isolation.result": (value, reason),
        "isolation.culprits": (sorted(culprits), reason),
    }
    return Ending("finished", OK, reason, facts)


def result_fact(job: str) -> str:
    return RESULT_FACTS.get(job, f"{job}.result")


def _invalid(reason: str) -> Ending:
    return Ending("failed", INVALID, reason)


def _missing_variants(spec: Mapping[str, Any], evidence: Sequence[EvidenceFile]) -> list[str]:
    if not spec.get("files"):
        return []
    return sorted(set(spec["variants"]) - {item.variant for item in evidence})


def _reason(result: Result) -> str:
    return str(result.output.get("reason") or "")[:MAX_REASON]


def _describe_findings(findings: Any) -> str:
    """Turn the findings into the text the next builder reads, one per line."""
    if not isinstance(findings, Sequence) or isinstance(findings, str):
        return ""
    lines = [item if isinstance(item, str) else _describe_finding(item) for item in findings]
    return "\n".join(line for line in lines if line)[:MAX_REASON]


def _describe_finding(finding: Any) -> str:
    if not isinstance(finding, Mapping):
        return ""
    return "; ".join(f"{name}: {value}" for name, value in finding.items() if value)


def _parse_evidence(item: Any) -> EvidenceFile:
    try:
        found = EvidenceFile(
            str(item["name"]),
            str(item["variant"]),
            item["sha256"],
            int(item["size"]),
            str(item.get("media_type", "")),
        )
    except (KeyError, TypeError, ValueError) as error:
        raise invalid("each evidence needs `name`, `variant`, `sha256` and `size`") from error
    if not isinstance(found.sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", found.sha256):
        raise invalid(f"the sha256 of {found.name} is not valid")
    return found


def _seconds(value: Any) -> float:
    return (
        float(value) if isinstance(value, int | float) and not isinstance(value, bool) and value > 0 else 0.0
    )
