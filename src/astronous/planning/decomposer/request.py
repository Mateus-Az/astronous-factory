"""Turns text (YAML or JSON) into a `Request`. Shape errors only; the rules live in `validate`."""

from typing import Any

import yaml

from astronous.planning.decomposer.model import MalformedRequestError, Request


def parse_request(text: str) -> Request:
    """Parse a request. Without `slices`, a title or text at the top level makes a one-slice request.

    Raises:
        MalformedRequestError: The text is not YAML, or `slices` is not a list of mappings.
    """
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as error:
        raise MalformedRequestError(f"the request is not valid YAML or JSON: {error}") from error
    if not isinstance(data, dict):
        raise MalformedRequestError("the request must be a mapping with `request` and `slices`")
    slices = _slices(data)
    return Request(
        summary=str(data.get("request") or ""),
        slices=slices,
        parent=_optional_text(data.get("parent")),
        strategy=str(data.get("strategy", "vertical")),
    )


def _slices(data: dict[str, Any]) -> list[dict[str, Any]]:
    if "slices" not in data:
        return [data] if "title" in data or "text" in data else []
    slices = data["slices"]
    if not isinstance(slices, list) or not all(isinstance(entry, dict) for entry in slices):
        raise MalformedRequestError("`slices` must be a list of mappings")
    return slices


def _optional_text(value: Any) -> str | None:
    return None if value is None else str(value)
