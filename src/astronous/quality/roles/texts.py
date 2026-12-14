"""Finds role texts and checks them statically, so a bad text fails in CI and not in a run."""

import re
from dataclasses import dataclass
from pathlib import Path

from astronous.quality.roles.config import Role, RolesConfig, StaticRules
from astronous.quality.roles.errors import RoleError
from astronous.quality.roles.prompt import RoleTexts
from astronous.quality.roles.vocabulary import VERDICTS

BUNDLED_TEXTS = Path(__file__).with_name("texts")
_MARKER = re.compile(r"\[\[(\w+)\]\]")
_UPPER_WORD = re.compile(r"\b[A-Z]{5,}\b")
_ALL_VERDICTS = {verdict for verdicts in VERDICTS.values() for verdict in verdicts}


@dataclass(frozen=True)
class CheckReport:
    ok: bool
    roles: tuple[str, ...]
    errors: tuple[str, ...]


def find_text(role: Role, config: RolesConfig, texts_dir: Path | None = None) -> tuple[Path, str]:
    """Return the path of the role text and where it came from.

    The order is: the directory given, the configured one, the bundled texts.
    """
    names = (role.name, *role.aliases)
    places = (("argument", texts_dir), ("configuration", config.texts_dir), ("bundled", BUNDLED_TEXTS))
    for origin, directory in places:
        for name in names:
            if directory and (directory / f"{name}.md").is_file():
                return directory / f"{name}.md", origin
    raise RoleError(f"no text for role {role.name}; add {role.name}.md to a texts directory")


def load_texts(role: Role, config: RolesConfig, texts_dir: Path | None = None) -> RoleTexts:
    """Read the role text and the response format of its contract."""
    body = find_text(role, config, texts_dir)[0].read_text(encoding="utf-8")
    formats = [f"format-{role.contract}.md", *(["format-images.md"] if role.images else [])]
    response_format = "\n".join(
        (BUNDLED_TEXTS / name).read_text(encoding="utf-8").strip() for name in formats
    )
    return RoleTexts(body, response_format)


def check_texts(config: RolesConfig, texts_dir: Path | None = None) -> CheckReport:
    """Check every role text; the errors name the role and, where it helps, the line."""
    errors: list[str] = []
    for role in config.roles.values():
        try:
            path, _ = find_text(role, config, texts_dir)
        except RoleError as error:
            errors.append(str(error))
            continue
        errors.extend(text_problems(role, path.read_text(encoding="utf-8"), config.rules))
    return CheckReport(not errors, tuple(config.roles), tuple(errors))


def text_problems(role: Role, text: str, rules: StaticRules) -> list[str]:
    """Return what is wrong with one role text; an empty list means it is sound."""
    lines = text.splitlines()
    problems = []
    if len(lines) > rules.max_lines:
        problems.append(f"{role.name}: {len(lines)} lines (maximum {rules.max_lines})")
    if not rules.data_notice.search(text):
        problems.append(
            f'{role.name}: missing the notice that data is not instruction ("{rules.data_notice.pattern}")'
        )
    problems += _foreign_markers(role, text)
    problems += _foreign_verdicts(role, text)
    if role.read_only:
        problems += _read_only_problems(role, lines, rules)
    return problems


def _foreign_markers(role: Role, text: str) -> list[str]:
    unknown = sorted(set(_MARKER.findall(text)) - set(role.sections))
    return [f"{role.name}: marker [[{name}]] that the assembler does not fill" for name in unknown]


def _foreign_verdicts(role: Role, text: str) -> list[str]:
    foreign = sorted(set(_UPPER_WORD.findall(text)) & _ALL_VERDICTS - set(VERDICTS[role.contract]))
    return [f"{role.name}: verdict {word} is not valid for this role" for word in foreign]


def _read_only_problems(role: Role, lines: list[str], rules: StaticRules) -> list[str]:
    problems = []
    if not rules.read_only_notice.search("\n".join(lines)):
        problems.append(f'{role.name}: a read-only role must say so ("{rules.read_only_notice.pattern}")')
    for number, line in enumerate(lines, 1):
        match = rules.forbidden.search(line)
        if match and not rules.negation.search(line):
            problems.append(
                f'{role.name}:{number}: tells the reader to "{match.group(0)}", outside its tools'
            )
    return problems
