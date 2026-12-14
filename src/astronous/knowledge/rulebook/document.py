"""A Markdown file with front matter: reads its fields with their line numbers, and changes one field in place.

Knows nothing about rules. Changing a field keeps the comments, the order and the text a person wrote.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import yaml

from astronous.common.errors import AstronousError

_HEADER = re.compile(r"\A---[ \t]*\n(.*?)^---[ \t]*(?:\n|\Z)", re.DOTALL | re.MULTILINE)
_MAX_HEADER_CHARS = 4096
_Loader: Any = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


class DocumentError(AstronousError):
    """The front matter cannot be read. `line` counts from the start of the file."""

    def __init__(self, line: int, message: str) -> None:
        super().__init__(message)
        self.line = line


@dataclass(frozen=True)
class Document:
    fields: Mapping[str, Any] = field(default_factory=dict)
    lines: Mapping[str, int] = field(default_factory=dict)
    body: str = ""


def plain_lines(text: str) -> str:
    """Drop what some editors add: a byte order mark and carriage returns."""
    return text.removeprefix("﻿").replace("\r\n", "\n")


def read_document(text: str) -> Document:
    """Split a file into front matter and body. Without front matter everything is body.

    Raises:
        DocumentError: The front matter is open, is not a YAML mapping, or repeats a field.
    """
    header = _header(text)
    if header is None:
        return Document(body=text.strip())
    node, values = _parse(header[1])
    lines: dict[str, int] = {}
    for key, _ in node.value if node else ():
        if key.value in lines:
            raise DocumentError(key.start_mark.line + 2, f"`{key.value}` is written twice; keep one")
        lines[str(key.value)] = key.start_mark.line + 2
    return Document({str(key): value for key, value in values.items()}, lines, text[header.end() :].strip())


def set_fields(text: str, changes: Mapping[str, str | list[str] | None]) -> str:
    """Write the changed fields; `None` removes one. Everything else stays as it was."""
    header = _header(text)
    node = _parse(header[1])[0] if header else None
    lines = header[1].splitlines() if header else []
    spans = {key.value: _span(key, value, lines) for key, value in node.value} if node else {}
    added = [
        _written(name, value) for name, value in changes.items() if value is not None and name not in spans
    ]
    for name, (start, end) in sorted(spans.items(), key=lambda item: item[1], reverse=True):
        if name in changes:
            value = changes[name]
            lines[start:end] = [] if value is None else [_written(name, value)]
    written = "\n".join([*lines, *added]).strip("\n")
    body = text[header.end() :] if header else text
    return f"---\n{written}\n---\n{body}" if written else body


def _header(text: str) -> re.Match[str] | None:
    found = _HEADER.match(text)
    if found is None and re.match(r"---[ \t]*\n", text):
        raise DocumentError(1, "the front matter has no closing `---` line")
    if found and len(found[1]) > _MAX_HEADER_CHARS:
        raise DocumentError(1, f"the front matter is longer than {_MAX_HEADER_CHARS} characters")
    return found


def _parse(header: str) -> tuple[yaml.MappingNode | None, dict[Any, Any]]:
    loader = _Loader(header)
    try:
        node = loader.get_single_node()
        values = loader.construct_document(node) if node else {}
    except yaml.YAMLError as error:
        mark = getattr(error, "problem_mark", None)
        reason = getattr(error, "problem", None) or "unreadable text"
        raise DocumentError(
            mark.line + 2 if mark else 1,
            f"the front matter is not valid YAML ({reason}); put text with special characters in 'single quotes'",
        ) from error
    except (RecursionError, ValueError) as error:
        raise DocumentError(1, f"the front matter cannot be read: {error}") from error
    finally:
        loader.dispose()
    if node is None:
        return None, {}
    if not isinstance(node, yaml.MappingNode) or not isinstance(values, dict):
        raise DocumentError(2, "the front matter must be lines like `project: web-shop`")
    if node.flow_style:
        raise DocumentError(2, "write one field per line, without { }")
    return node, values


def _span(key: yaml.Node, value: yaml.Node, lines: list[str]) -> tuple[int, int]:
    """Return the lines a field takes. The comments that follow a list belong to the next field."""
    start, end = key.start_mark.line, value.end_mark.line + (value.end_mark.column > 0)
    while end > start + 1 and (not lines[end - 1].strip() or lines[end - 1].lstrip().startswith("#")):
        end -= 1
    return start, max(end, start + 1)


def _written(name: str, value: str | list[str]) -> str:
    if name == "state":
        return f"state: {value}"
    if isinstance(value, list):
        return f"{name}: {_dumped(value, in_one_line=True)}"
    return _dumped({name: value}, in_one_line=False)


def _dumped(value: Any, in_one_line: bool) -> str:
    written = yaml.safe_dump(value, default_flow_style=in_one_line, allow_unicode=True, width=100_000)
    return str(written).strip()
