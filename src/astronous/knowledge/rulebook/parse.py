"""Turns the text of a file into a rule or a skill, or says what is wrong and on which line. Pure."""

import difflib
import re
import unicodedata
from collections.abc import Mapping
from typing import Any

from astronous.knowledge.rulebook.document import Document, DocumentError, plain_lines, read_document
from astronous.knowledge.rulebook.globs import check_pattern
from astronous.knowledge.rulebook.model import (
    ACTIVE,
    CHECK_KINDS,
    DIMENSIONS,
    DRAFT,
    STATES,
    Check,
    Problem,
    Rule,
    RulebookError,
    Scope,
    Skill,
)

RULE_FIELDS = (*DIMENSIONS, "state", "topic", *CHECK_KINDS, "timeout")
SKILL_FIELDS = ("name", "description", *DIMENSIONS, "state")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
MAX_PATTERN_CHARS = 500
MAX_TIMEOUT_S = 1800
_SIZE = re.compile(r"\s*(\d{1,12})\s*(lines?|bytes|B|KB|MB)\s*", re.IGNORECASE)
_BYTES = {"bytes": 1, "b": 1, "kb": 1024, "mb": 1024 * 1024}
_HIDDEN = frozenset("‎‏‪‫‬‭‮⁦⁧⁨⁩")
"""Characters that make a text look different from what an agent reads."""


def parse_rule(name: str, content: bytes, origin: str = "") -> Rule:
    """Read one rule.

    Raises:
        RulebookError: With every problem of the file.
    """
    fields = _Fields(f"rules/{name}.md", content, RULE_FIELDS)
    if not fields.document.body:
        fields.refuse("", "the rule has no text; write what the agent should do below the front matter")
    check = _check(fields)
    rule = Rule(
        name=name,
        text=fields.document.body,
        scope=_scope(fields, origin),
        # A rule that can block work waits for a person who has seen what it would block.
        state=fields.state(DRAFT if check else ACTIVE),
        topic=fields.text("topic"),
        check=check,
        origin=origin,
    )
    fields.finish()
    return rule


def parse_skill(
    name: str, content: bytes, files: Mapping[str, str], scripts: tuple[str, ...], origin: str = ""
) -> Skill:
    """Read the `SKILL.md` of one skill.

    Raises:
        RulebookError: With every problem of the file.
    """
    fields = _Fields(f"skills/{name}/SKILL.md", content, SKILL_FIELDS, other_fields_allowed=True)
    for required in ("name", "description"):
        if not fields.text(required):
            fields.refuse(required, f"`{required}` is missing; a skill needs `name` and `description`")
    written = fields.text("name")
    if written and written != name:
        fields.refuse("name", f"the name is {written!r} and the folder is {name!r}; use the same")
    if not fields.document.body:
        fields.refuse("", "the skill has no instructions below the front matter")
    skill = Skill(
        name=name,
        description=" ".join(fields.text("description").split()),
        scope=_scope(fields, origin),
        state=fields.state(ACTIVE),
        files=files,
        scripts=scripts,
        origin=origin,
    )
    fields.finish()
    return skill


def check_name(name: str) -> str:
    """Return what is wrong with the name of a rule or a skill, or an empty text."""
    if NAME.fullmatch(name):
        return ""
    return f"{name!r} is not a valid name; use up to 64 letters, digits, `.`, `_` and `-`"


class _Fields:
    """Reads the fields of one file and remembers everything that is wrong with it."""

    def __init__(
        self, place: str, content: bytes, known: tuple[str, ...], other_fields_allowed: bool = False
    ) -> None:
        self._place = place
        self._problems: list[Problem] = []
        self.document = Document()
        try:
            text = plain_lines(content.decode("utf-8"))
            self.document = read_document(text)
        except UnicodeDecodeError as error:
            line = content[: error.start].count(b"\n") + 1
            raise RulebookError(Problem(f"{place}:{line}", "the file is not UTF-8 text")) from error
        except DocumentError as error:
            raise RulebookError(Problem(f"{place}:{error.line}", str(error))) from error
        self._refuse_hidden_characters(text)
        self._refuse_unknown_fields(known, other_fields_allowed)

    def refuse(self, name: str, message: str) -> None:
        line = self.document.lines.get(name, 1)
        self._problems.append(Problem(f"{self._place}:{line}", message))

    def finish(self) -> None:
        if self._problems:
            raise RulebookError(*self._problems)

    def has(self, name: str) -> bool:
        return self.document.fields.get(name) is not None

    def text(self, name: str) -> str:
        values = self.texts(name)
        if len(values) > 1:
            self.refuse(name, f"`{name}` takes one value, not a list")
        return values[0] if values else ""

    def texts(self, name: str) -> tuple[str, ...]:
        """Read one value or a list. A number is taken as it was written; a YAML yes/no is refused."""
        value = self.document.fields.get(name)
        if value is None:
            return ()
        values = value if isinstance(value, list) else [value]
        if not values or any(
            isinstance(one, bool) or not isinstance(one, str | int | float) for one in values
        ):
            self.refuse(name, f"`{name}` must be text or a list of texts; put it in 'single quotes'")
            return ()
        return tuple(str(one) for one in values)

    def state(self, default: str) -> str:
        value = self.document.fields.get("state", default)
        if isinstance(value, bool):
            # YAML reads an unquoted `on` and `off` as true and false.
            return ACTIVE if value else "off"
        if value not in STATES:
            self.refuse("state", f"`state` is {value!r}; use one of {', '.join(STATES)}")
            return default
        return str(value)

    def _refuse_hidden_characters(self, text: str) -> None:
        for number, line in enumerate(text.split("\n"), 1):
            if any(one in _HIDDEN or (one != "\t" and unicodedata.category(one) == "Cc") for one in line):
                message = "has an invisible control character; delete it and write the line again"
                self._problems.append(Problem(f"{self._place}:{number}", message))

    def _refuse_unknown_fields(self, known: tuple[str, ...], others_allowed: bool) -> None:
        for name in self.document.fields:
            if name in known:
                continue
            near = difflib.get_close_matches(name, known, 1, 0.75)
            if near:
                self.refuse(name, f"unknown field `{name}`; did you mean `{near[0]}`?")
            elif not others_allowed:
                self.refuse(name, f"unknown field `{name}`; a rule has {', '.join(known)}")


def _scope(fields: _Fields, origin: str) -> Scope:
    named = {name: fields.texts(name) for name in DIMENSIONS}
    for name in DIMENSIONS:
        wrong = check_pattern if name == "path" else check_name
        for value in named[name]:
            if reason := wrong(value):
                fields.refuse(
                    name, f"`{name}`: {value!r} {reason}" if name == "path" else f"`{name}`: {reason}"
                )
    if origin:
        # A project speaks only for itself, whatever its files say.
        named["project"] = (origin,)
    return Scope(**named)


def _check(fields: _Fields) -> Check | None:
    kinds = [kind for kind in CHECK_KINDS if fields.has(kind)]
    if len(kinds) > 1:
        fields.refuse(kinds[1], f"one rule has one check; move `{kinds[1]}` to a rule of its own")
    timeout = _timeout(fields)
    if not kinds:
        return None
    kind = kinds[0]
    value = _CHECK_READERS[kind](fields, kind)
    if timeout is not None and kind != "command":
        fields.refuse("timeout", "`timeout` is only for a rule with `command`")
    return Check(kind, value, timeout)


def _timeout(fields: _Fields) -> float | None:
    value: Any = fields.document.fields.get("timeout")
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float) or not 0 < value <= MAX_TIMEOUT_S:
        fields.refuse("timeout", f"`timeout` is a number of seconds, up to {MAX_TIMEOUT_S}")
        return None
    return float(value)


def _pattern(fields: _Fields, kind: str) -> tuple[str, ...]:
    pattern = fields.text(kind)
    if len(pattern) > MAX_PATTERN_CHARS:
        fields.refuse(kind, f"the pattern is longer than {MAX_PATTERN_CHARS} characters; write two rules")
        return ()
    try:
        accepts_nothing = re.compile(pattern).search("") is not None
    except (re.error, OverflowError, RecursionError) as error:
        fields.refuse(
            kind, f"the pattern is not a regular expression ({error}); put `\\` before a special character"
        )
        return ()
    if accepts_nothing:
        fields.refuse(kind, "the pattern fits an empty line, so it says nothing; write what to look for")
    return (pattern,)


def _path_patterns(fields: _Fields, kind: str) -> tuple[str, ...]:
    patterns = fields.texts(kind)
    for pattern in patterns:
        if reason := check_pattern(pattern):
            fields.refuse(kind, f"`{kind}`: {pattern!r} {reason}")
    return patterns


def _size(fields: _Fields, kind: str) -> tuple[str, ...]:
    found = _SIZE.fullmatch(fields.text(kind))
    if not found or not int(found[1]):
        fields.refuse(kind, f"`{kind}` is an amount and a unit, like `400 lines` or `200 KB`")
        return ()
    unit = found[2].lower()
    if unit.startswith("line"):
        return (found[1], "lines")
    return (str(int(found[1]) * _BYTES[unit]), "bytes")


def _command(fields: _Fields, kind: str) -> tuple[str, ...]:
    value = fields.document.fields[kind]
    if not isinstance(value, list):
        fields.refuse(kind, "`command` is a list, like [npm, run, lint]; no shell reads it")
        return ()
    arguments = fields.texts(kind)
    if arguments and not arguments[0]:
        fields.refuse(kind, "the program of the command is empty")
    return arguments


_CHECK_READERS = {
    "forbid": _pattern,
    "require": _pattern,
    "forbid_path": _path_patterns,
    "max_size": _size,
    "command": _command,
}
