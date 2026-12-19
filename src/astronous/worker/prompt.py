"""Turns the request the coordinator sent into the prompt of a role. Every text of the request stays quoted as data."""

import secrets
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from astronous.common.commands import shown
from astronous.common.files import write_text
from astronous.common.paths import own_command
from astronous.quality.roles import PromptRequest, RolesConfig, assemble, assemble_next, load_texts
from astronous.quality.roles.request import Image, PreviousRound
from astronous.worker.mailbox import READER
from astronous.worker.model import Job

OUTBOX = "outbox"
"""The only folder of a job, besides its tree, that its agent may write."""
OUTPUT_FILE = f"{OUTBOX}/output.json"
MESSAGES = f"{OUTBOX}/messages"
WHOLE_CHANGE = f"{OUTBOX}/change.diff"
"""What a reviewer may read when its prompt holds only a part of the diff."""


@dataclass(frozen=True)
class Material:
    """What the worker found out about a job, beside what the coordinator sent."""

    folder: Path
    diff: str = ""
    """What a reviewer judges; a builder starts with none."""
    diff_from: str = ""
    """The commit this role reviewed before, when `diff` is only what came after it."""
    pack: str = ""
    orders: str = ""
    """The rules a person wrote for this work."""
    reads_messages: bool = True
    """Whether `message_command` works where the agent runs; a command that fails would cost it a turn."""
    message_files: str = ""
    """The folder of the messages, for an agent that may not run that command."""
    skill_files: bool = False
    """The skills in `orders` are files of this job, so a conversation that goes on has to read where they are now."""
    images: tuple[Image, ...] = ()
    """Pictures of the commit on this machine, for a role that judges them."""


def build_prompt(job: Job, config: RolesConfig, material: Material) -> str:
    """Write all that an agent has to know."""
    request = _request(job, config, material)
    prompt = assemble(config, request, load_texts(config.role(job.role), config), _nonce).prompt
    return f"{prompt}\n{_message_notice(material)}{material.orders}"


def build_next_prompt(job: Job, config: RolesConfig, material: Material) -> str:
    """Write only what changed since the same conversation ended, and leave the whole text beside its answer."""
    complete = material.folder / OUTBOX / "prompt.md"
    write_text(complete, build_prompt(job, config, material))
    # LIMIT: a rule a person changes meanwhile is only in the complete text; the checks of the rulebook still hold it.
    prompt = assemble_next(config, _request(job, config, material), str(complete), _nonce).prompt
    return f"{prompt}\n{_message_notice(material)}{material.orders if material.skill_files else ''}"


def _nonce() -> str:
    return secrets.token_hex(6)


def _request(job: Job, config: RolesConfig, material: Material) -> PromptRequest:
    role, given, folder = config.role(job.role), job.input, material.folder
    previous = _previous_round(given)
    return PromptRequest(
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
        diff_text=material.diff,
        diff_path=str(folder / WHOLE_CHANGE),
        diff_from=material.diff_from,
        images=material.images,
        pack_text=material.pack,
        previous_round=previous,
        notes=_texts(given.get("notes")),
        batch_summary=given.get("batch"),
        result_file=str(folder / OUTPUT_FILE),
    )


def message_command(root: Path) -> tuple[str, ...]:
    """Return the command that shows the messages below `root` that were not read yet."""
    return (*own_command("knowledge.messaging"), "--root", str(root), "read", READER, "--quiet")


def _message_notice(material: Material) -> str:
    if material.message_files:
        return (
            "## Messages\nBefore each commit and before you finish, read every file in this folder and follow "
            f"what it says; an empty folder means nothing is new:\n{material.message_files}\n"
        )
    if not material.reads_messages:
        return ""
    return (
        "## Messages\nBefore each commit and before you finish, run this and follow what it says; "
        f"no output means nothing is new:\n{shown(message_command(material.folder / MESSAGES))}\n"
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
    reviewed = _text(given, "reviewed")
    contested = tuple(f"{item['finding']} | proof: {item['proof']}" for item in given.get("contested") or ())
    if not (findings or reviewed or contested):
        return None
    return PreviousRound(reviewed, findings, contested=contested)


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
