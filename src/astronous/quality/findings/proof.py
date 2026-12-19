"""Reads the proof a finding claims to have. Pure: it never runs the command and never opens a file."""

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import PurePosixPath

from astronous.quality.findings.errors import ProofError
from astronous.quality.findings.model import Finding
from astronous.quality.programs import split_command

REPRODUCTION, CRITERION, RULE = "reproduction", "criterion", "rule"
_SHELL_TOKENS = frozenset({"|", "||", "&", "&&", ";", "<", ">", ">>", "2>&1"})
_ASSIGNMENT = re.compile(r"[A-Za-z_]\w*=")
_RULE = re.compile(r"`?(?P<file>[^\s:`]+)`?(?::\d+)?:\s+(?P<quote>\S.*)", re.DOTALL)
_QUOTE_MARKS = "`'\"“”‘’ \n"


@dataclass(frozen=True)
class Proof:
    """A command (`argv`), or a `quote` of the requirement or of the rule in `file`."""

    kind: str
    argv: tuple[str, ...] = ()
    file: str = ""
    quote: str = ""


def read_proof(finding: Finding) -> Proof:
    """Return the proof of a finding.

    Raises:
        ProofError: Nothing in it can be checked by code.
    """
    if finding.anchor_kind == REPRODUCTION:
        return Proof(REPRODUCTION, argv=_command(finding.anchor))
    if finding.anchor_kind == CRITERION and _plain(finding.anchor):
        return Proof(CRITERION, quote=_plain(finding.anchor))
    if finding.anchor_kind == RULE:
        return _rule(finding.anchor)
    raise ProofError("no proof: give a command that fails, a line of the requirement, or `file: rule text`")


def contains(text: str, quote: str, min_chars: int) -> bool:
    """Tell whether `quote` is in `text`, ignoring case, spacing and Markdown marks.

    A quote shorter than `min_chars` proves nothing unless it is a whole line.
    """
    wanted = _words(quote)
    if len(wanted) >= min_chars:
        return wanted in _words(text)
    return bool(wanted) and any(wanted == _words(line) for line in text.splitlines())


def proof_key(finding: Finding) -> str:
    """Identify a finding across rounds, where line numbers and wording change but the proof does not."""
    if finding.anchor_kind == REPRODUCTION:
        return digest(REPRODUCTION, " ".join(finding.anchor.split()))
    return digest(finding.anchor_kind, finding.file, _words(finding.anchor))


def digest(*parts: object) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


def _command(anchor: str) -> tuple[str, ...]:
    try:
        argv = tuple(split_command(anchor.strip().strip("`")))
    except ValueError as error:
        raise ProofError(f"the command cannot be read ({error}); check its quotes") from error
    if not argv:
        raise ProofError("the command is empty")
    if _SHELL_TOKENS.intersection(argv) or _ASSIGNMENT.match(argv[0]):
        raise ProofError(
            "give one program with its arguments, without a pipe, redirection or assignment (use `env NAME=value ...`)"
        )
    return argv


def _rule(anchor: str) -> Proof:
    match = _RULE.fullmatch(anchor.strip())
    quote = _plain(match["quote"]) if match else ""
    if match is None or not quote:
        raise ProofError("name the rule as `file: text of the rule`")
    path = PurePosixPath(match["file"])
    if path.is_absolute() or ".." in path.parts:
        raise ProofError(f"the rule file must be inside the project: {path}")
    return Proof(RULE, file=path.as_posix(), quote=quote)


def _plain(text: str) -> str:
    return text.strip(_QUOTE_MARKS)


def _words(text: str) -> str:
    return " ".join(re.sub(r"[`*_>#]|^\s*[-+]\s", " ", text, flags=re.MULTILINE).split()).casefold()
