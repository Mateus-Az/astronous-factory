"""What the caller knows about one piece of work when it asks for a role prompt."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from astronous.quality.roles.errors import RoleError
from astronous.quality.roles.vocabulary import RISKS

_HEX = re.compile(r"[0-9a-fA-F]+")
_UNSAFE_IN_INSTRUCTION = re.compile(r"[\x00-\x1f\x7f`]")


@dataclass(frozen=True)
class Image:
    path: str
    label: str = ""
    claim: str = ""


@dataclass(frozen=True)
class PreviousRound:
    reviewed_sha: str = ""
    open_findings: tuple[str, ...] = ()
    refuted_with_proof: tuple[str, ...] = ()
    round_limit: int | None = None
    contested: tuple[str, ...] = ()
    """Findings the builder disputes, each with its proof; open until a reviewer accepts."""


@dataclass(frozen=True)
class PromptRequest:
    role: str
    round_number: int = 1
    risk: str = "medium"
    work_id: str = ""
    title: str = ""
    base: str = ""
    tip_sha: str = ""
    worktree_path: str = ""
    commit_mode: str = ""
    criteria: tuple[str, ...] = ()
    scope_areas: tuple[str, ...] = ()
    other_work: tuple[str, ...] = ()
    delivery_text: str = ""
    diff_text: str = ""
    diff_path: str = ""
    images: tuple[Image, ...] = ()
    diff_from: str = ""
    """Where `diff_text` starts when it is only what came after an earlier review; empty for the whole change."""
    pack_text: str = ""
    """What else is known about this work, within its own size limit."""
    previous_round: PreviousRound | None = None
    notes: tuple[str, ...] = ()
    """What people added about this work after it was asked, each with its author."""
    batch_summary: Mapping[str, Any] | None = None
    required_scenes: tuple[str, ...] = ()
    result_file: str = ""


def request_from_mapping(data: Mapping[str, Any]) -> PromptRequest:
    """Build a request from parsed JSON or YAML.

    Raises:
        RoleError: A field has the wrong type or an out-of-range value.
    """
    round_number = data.get("round", 1)
    if not isinstance(round_number, int) or isinstance(round_number, bool) or round_number < 1:
        raise RoleError("round must be an integer of at least 1")
    risk = data.get("risk") or "medium"
    if risk not in RISKS:
        raise RoleError(f"risk must be one of: {', '.join(RISKS)}")
    tip_sha = _text(data, "tip_sha")
    if tip_sha and not _HEX.fullmatch(tip_sha):
        raise RoleError("tip_sha must be a hexadecimal commit id")
    previous = data.get("previous_round")
    result_file = _text(data, "result_file")
    if _UNSAFE_IN_INSTRUCTION.search(result_file):
        raise RoleError("result_file must be a plain path: no line breaks, control characters or backticks")
    return PromptRequest(
        role=_text(data, "role"),
        round_number=round_number,
        risk=risk,
        work_id=_text(data, "work_id"),
        title=_text(data, "title"),
        base=_text(data, "base"),
        tip_sha=tip_sha,
        worktree_path=_text(data, "worktree_path"),
        commit_mode=_text(data, "commit_mode"),
        criteria=_strings(data, "criteria"),
        scope_areas=_strings(data, "scope_areas"),
        other_work=_strings(data, "other_work"),
        delivery_text=_text(data, "delivery_text"),
        diff_text=_text(data, "diff_text"),
        diff_path=_text(data, "diff_path"),
        diff_from=_text(data, "diff_from"),
        pack_text=_text(data, "pack_text"),
        notes=_strings(data, "notes"),
        images=tuple(_image(item) for item in _list(data, "images")),
        previous_round=_previous_round(previous) if previous else None,
        batch_summary=_optional_mapping(data, "batch_summary"),
        required_scenes=_strings(data, "required_scenes"),
        result_file=result_file,
    )


def _text(data: Mapping[str, Any], key: str) -> str:
    value = data.get(key)
    return "" if value is None else str(value)


def _list(data: Mapping[str, Any], key: str) -> list[Any]:
    value = data.get(key)
    if value is None:
        return []
    if not isinstance(value, list):
        raise RoleError(f"{key} must be a list")
    return value


def _strings(data: Mapping[str, Any], key: str) -> tuple[str, ...]:
    return tuple(str(item) for item in _list(data, key))


def _optional_mapping(data: Mapping[str, Any], key: str) -> Mapping[str, Any] | None:
    value = data.get(key)
    if value is not None and not isinstance(value, Mapping):
        raise RoleError(f"{key} must be a mapping")
    return value or None


def _image(item: Any) -> Image:
    if not isinstance(item, Mapping) or not item.get("path"):
        raise RoleError("each image needs a path")
    return Image(str(item["path"]), _text(item, "label"), _text(item, "claim"))


def _previous_round(item: Any) -> PreviousRound:
    if not isinstance(item, Mapping):
        raise RoleError("previous_round must be a mapping")
    limit = item.get("round_limit")
    if limit is not None and (not isinstance(limit, int) or isinstance(limit, bool) or limit < 1):
        raise RoleError("previous_round.round_limit must be an integer of at least 1")
    return PreviousRound(
        reviewed_sha=_text(item, "reviewed_sha"),
        open_findings=_strings(item, "open_findings"),
        refuted_with_proof=_strings(item, "refuted_with_proof"),
        round_limit=limit,
        contested=_strings(item, "contested"),
    )
