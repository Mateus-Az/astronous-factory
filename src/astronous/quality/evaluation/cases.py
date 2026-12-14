"""Reads case folders: `case.yaml`, the optional folders `project/` and `checks/`, and `solutions.yaml`."""

import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from astronous.common import files
from astronous.common.errors import ConfigError
from astronous.quality.evaluation.fields import Fields
from astronous.quality.evaluation.model import Case, Check, Decision, Solution
from astronous.quality.evaluation.trees import Tree, check_relative, digest

BUILT_IN = Path(__file__).with_name("cases")
BUILT_IN_NAME = "built-in"
NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
MAX_CASES = 1000

_CASE_KEYS = frozenset({"summary", "request", "files", "setup", "check_files", "checks", "origin"})
_KINDS = ("command", "decision", "changed_within", "answer_matches", "minimum_parts", "judge")
_CHECK_KEYS = frozenset({"name", "timeout", *_KINDS})
_SOLUTION_KEYS = frozenset({"decision", "text", "parts", "files", "folder", "deleted"})


def load_cases(sources: Sequence[str], base: Path) -> tuple[Case, ...]:
    """Load cases in name order from `built-in`, case folders, or folders that hold case folders.

    Raises:
        ConfigError: A folder has no case, a case is malformed, or two cases share a name.
    """
    folders = [folder for source in sources for folder in _case_folders(source, base)]
    if not folders or len(folders) > MAX_CASES:
        raise ConfigError(f"found {len(folders)} cases; a campaign needs 1 to {MAX_CASES}")
    cases: dict[str, Case] = {}
    for folder in folders:
        case = load_case(folder)
        if case.name in cases:
            raise ConfigError(f"two cases are named {case.name!r}; rename the folder {folder}")
        cases[case.name] = case
    return tuple(cases[name] for name in sorted(cases))


def load_case(folder: Path) -> Case:
    """Read one case.

    Raises:
        ConfigError: The folder is not a case, or a field is wrong; the message names the place.
    """
    path = folder / "case.yaml"
    content = files.read_yaml(path)
    if content is None:
        raise ConfigError(f"{path} does not exist or is empty; a case is a folder with a case.yaml")
    if not NAME.fullmatch(folder.name):
        raise ConfigError(f"{folder}: a case folder is named with lowercase letters, digits, _ and -")
    fields = Fields(str(path), content, _CASE_KEYS)
    request, setup = fields.text("request"), fields.commands("setup")
    project = _tree(fields, "files", folder / "project")
    check_files = _tree(fields, "check_files", folder / "checks")
    checks = _checks(fields)
    return Case(
        name=folder.name,
        summary=fields.text("summary"),
        request=request,
        project=project,
        setup=setup,
        check_files=check_files,
        checks=checks,
        solutions=_solutions(folder),
        fingerprint=digest(
            request, repr(setup), repr(checks), project.fingerprint(), check_files.fingerprint()
        ),
    )


def _case_folders(source: str, base: Path) -> list[Path]:
    folder = BUILT_IN if source == BUILT_IN_NAME else (base / Path(source).expanduser()).resolve()
    if (folder / "case.yaml").is_file():
        return [folder]
    found = sorted(path.parent for path in folder.glob("*/case.yaml"))
    if not found:
        raise ConfigError(f"{folder} has no case.yaml, and no folder in it has one")
    return found


def _tree(fields: Fields, key: str, folder: Path | None) -> Tree:
    inline = {check_relative(path): text for path, text in fields.text_by_name(key).items()}
    return Tree(inline, folder if folder and folder.is_dir() else None)


def _checks(fields: Fields) -> tuple[Check, ...]:
    raw = fields.raw("checks")
    if not isinstance(raw, list) or not raw:
        raise fields.error("checks", "must be a list with at least one check")
    checks = tuple(_check(f"{fields.where}.checks[{index}]", value) for index, value in enumerate(raw))
    names = [check.name for check in checks]
    if len(set(names)) < len(names):
        raise fields.error("checks", "two checks have the same name")
    if all(check.judge for check in checks):
        raise fields.error("checks", "at least one check must be decided by code, not by a judge")
    return checks


def _check(where: str, value: Any) -> Check:
    fields = Fields(where, value, _CHECK_KEYS)
    kinds = [kind for kind in _KINDS if fields.has(kind)]
    if len(kinds) != 1:
        raise ConfigError(f"{where}: needs exactly one of {', '.join(_KINDS)}")
    kind = kinds[0]
    return Check(
        name=fields.text("name"),
        timeout_s=fields.duration("timeout", "1m"),
        command=fields.command() if kind == "command" else (),
        decision=_decisions(fields) if kind == "decision" else (),
        changed_within=fields.texts("changed_within") if kind == "changed_within" else None,
        answer_matches=_expression(fields) if kind == "answer_matches" else "",
        minimum_parts=fields.whole("minimum_parts", 1, maximum=100) if kind == "minimum_parts" else 0,
        judge=fields.text("judge", "") if kind == "judge" else "",
    )


def _decisions(fields: Fields) -> tuple[str, ...]:
    return tuple(_decision(fields, text) for text in fields.texts("decision"))


def _decision(fields: Fields, text: str) -> str:
    if text not in set(Decision):
        raise fields.error("decision", f"unknown decision {text!r}; known: {', '.join(Decision)}")
    return text


def _expression(fields: Fields) -> str:
    text = fields.text("answer_matches")
    try:
        re.compile(text)
    except re.error as error:
        raise fields.error("answer_matches", f"is not a regular expression: {error}") from error
    return text


def _solutions(folder: Path) -> tuple[Solution, ...]:
    path = folder / "solutions.yaml"
    content = files.read_yaml(path)
    if content is None:
        return ()
    groups = Fields(str(path), content, frozenset({"good", "bad"}))
    found = []
    for group in ("good", "bad"):
        members = groups.raw(group) or {}
        if not isinstance(members, dict):
            raise groups.error(group, "must map a solution name to its answer")
        found += [
            _solution(folder, f"{path}.{group}", str(name), group == "good", members[name])
            for name in sorted(members, key=str)
        ]
    return tuple(found)


def _solution(folder: Path, where: str, name: str, good: bool, value: Any) -> Solution:
    fields = Fields(f"{where}.{name}", value, _SOLUTION_KEYS)
    source = folder / check_relative(fields.text("folder")) if fields.has("folder") else None
    if source and not source.is_dir():
        raise fields.error("folder", f"{source} does not exist")
    return Solution(
        name=name,
        good=good,
        decision=_decision(fields, fields.text("decision")),
        text=fields.text("text", ""),
        parts=fields.texts("parts"),
        tree=_tree(fields, "files", source),
        deleted=tuple(check_relative(item) for item in fields.texts("deleted")),
    )
