"""Turns the request the coordinator sent into the prompt of a role. Every text of the request stays quoted as data."""

import secrets
import shlex
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from astronous.quality.roles import PromptRequest, RolesConfig, assemble, load_texts
from astronous.quality.roles.request import PreviousRound
from astronous.worker.mailbox import READER
from astronous.worker.model import Job

OUTBOX = "outbox"
"""The only folder of a job, besides its tree, that its agent may write."""
OUTPUT_FILE = f"{OUTBOX}/output.json"
MESSAGES = f"{OUTBOX}/messages"


def build_prompt(job: Job, config: RolesConfig, folder: Path, diff: str) -> str:
    """Write what the agent reads. `diff` is what a reviewer judges; a builder starts with none."""
    role = config.role(job.role)
    diff_file = folder / OUTBOX / "change.diff"
    if diff:
        diff_file.write_text(diff, encoding="utf-8")
    given = job.input
    previous = _previous_round(given)
    request = PromptRequest(
        role=job.role,
        round_number=max(int(given.get("round") or 1), 2 if previous else 1),
        work_id=job.subject,
        title=_text(given, "title"),
        base=job.place.expected_base or job.place.start_commit,
        tip_sha="" if role.contract == "builder" else job.place.start_commit,
        worktree_path=str((folder / "tree").resolve()),
        commit_mode="direct",
        criteria=_criteria(given),
        scope_areas=_texts(given.get("areas")),
        delivery_text=_text(given, "delivery"),
        diff_text=diff,
        diff_path=str(diff_file),
        previous_round=previous,
        batch_summary=given.get("batch"),
        result_file=str(folder / OUTPUT_FILE),
    )
    nonce = lambda: secrets.token_hex(6)  # noqa: E731
    prompt = assemble(config, request, load_texts(role, config), nonce).prompt
    return f"{prompt}\n{_message_notice(folder)}"


def _message_notice(folder: Path) -> str:
    # `-P` keeps the agent's own directory out of the module path, where a project could hide another package.
    command = [sys.executable, "-P", "-m", "astronous.knowledge.messaging"]
    command += ["--root", str(folder / MESSAGES), "read", READER, "--quiet"]
    return (
        "## Messages\nBefore each commit and before you finish, run this and follow what it says; "
        f"no output means nothing is new:\n{shlex.join(command)}\n"
    )


def _criteria(given: Mapping[str, Any]) -> tuple[str, ...]:
    request = _text(given, "text")
    answer = _text(given, "answer")
    return (
        *((f"The request: {request}",) if request else ()),
        *_texts(given.get("done_when")),
        *((f"A person answered: {answer}",) if answer else ()),
    )


def _previous_round(given: Mapping[str, Any]) -> PreviousRound | None:
    findings = tuple(_finding(item) for item in given.get("findings") or ())
    return PreviousRound(open_findings=findings) if findings else None


def _finding(item: Any) -> str:
    """Say which answer sent the work back and why, as the coordinator keeps it: `fact`, `value` and `reason`."""
    if not isinstance(item, Mapping):
        return str(item)
    return f"{item.get('fact', '')} is {item.get('value', '')}: {item.get('reason', '')}"


def _text(given: Mapping[str, Any], name: str) -> str:
    return str(given.get(name) or "")


def _texts(value: Any) -> tuple[str, ...]:
    if isinstance(value, str):
        return (value,) if value else ()
    return tuple(str(item) for item in value) if isinstance(value, Sequence) else ()
