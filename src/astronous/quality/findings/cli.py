"""Command line of the findings module."""

import argparse
import json
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any

from astronous.common.errors import AstronousError
from astronous.quality.findings.errors import FindingError
from astronous.quality.findings.local import Reviewed, Settler
from astronous.quality.findings.model import APPROVE, DOUBT, Review
from astronous.quality.findings.repository import read_change
from astronous.quality.findings.selection import plan_reviews
from astronous.quality.findings.service import PlanCase, review_plan
from astronous.quality.findings.settings import Settings, load_settings
from astronous.quality.roles import load_config
from astronous.quality.roles.vocabulary import EXIT_CODES, RISKS

USAGE_ERROR_CODE = 2
_MAX_INPUT_BYTES = 4 << 20
Result = tuple[dict[str, Any], int]


def main(argv: Sequence[str] | None = None, environ: Mapping[str, str] = os.environ) -> int:
    """Run one command and print its JSON result.

    Exit codes of `settle` and `plan`: 0 APPROVE, 1 CHANGES, 3 DOUBT. Any command exits with 2 on unusable input.
    """
    arguments = _parser().parse_args(argv)
    try:
        result, code = _COMMANDS[arguments.command](
            arguments, load_settings(arguments.config, environ), environ
        )
    except (AstronousError, OSError, UnicodeError) as error:
        print(json.dumps({"error": str(error)}), file=sys.stderr)
        return USAGE_ERROR_CODE
    print(json.dumps(result, indent=2))
    return code


def _reviewers(arguments: argparse.Namespace, settings: Settings, environ: Mapping[str, str]) -> Result:
    change = read_change(arguments.repository, arguments.base, arguments.commit)
    plan = plan_reviews(
        settings, load_config(None, environ), arguments.risk, list(change.files), change.changed_lines
    )
    return plan.to_dict(), 0


def _settle(arguments: argparse.Namespace, settings: Settings, environ: Mapping[str, str]) -> Result:
    reviewed = Reviewed(
        request=arguments.request,
        repository=arguments.repository,
        base=arguments.base,
        commit=arguments.commit,
        risk=arguments.risk,
        requirement=_read_text(arguments.requirement) if arguments.requirement else "",
        reviews=tuple(_read_review(text) for text in arguments.review),
    )
    outcome = _settler(settings, environ).settle(reviewed)
    return dict(outcome), EXIT_CODES[outcome["verdict"]]


def _plan(arguments: argparse.Namespace, settings: Settings, environ: Mapping[str, str]) -> Result:
    text = _read_text(arguments.plan)
    case = PlanCase(arguments.request, arguments.risk, tuple(arguments.area), text, arguments.author)
    settler = _settler(settings, environ)
    opinion = review_plan(case, settler.ledger(), settings, settler.adviser(arguments.repository))
    if opinion is None:
        return {"verdict": APPROVE, "reason": "the rule asks for no second opinion"}, 0
    unanswered = DOUBT if opinion.provider else APPROVE
    document = asdict(opinion) | {"verdict": opinion.verdict or unanswered}
    return document, EXIT_CODES[document["verdict"]]


def _answer(arguments: argparse.Namespace, settings: Settings, environ: Mapping[str, str]) -> Result:
    _settler(settings, environ).ledger().answer(
        arguments.request, arguments.finding, arguments.by, arguments.reason
    )
    return {"request": arguments.request, "closed": arguments.finding}, 0


def _scores(arguments: argparse.Namespace, settings: Settings, environ: Mapping[str, str]) -> Result:
    scores = _settler(settings, environ).ledger().scores(arguments.days)
    return {"days": arguments.days, "reviewers": [score.to_dict() for score in scores]}, 0


_COMMANDS = {"reviewers": _reviewers, "settle": _settle, "plan": _plan, "answer": _answer, "scores": _scores}


def _settler(settings: Settings, environ: Mapping[str, str]) -> Settler:
    return Settler(settings, load_config(None, environ), environ)


def _read_review(text: str) -> Review:
    name, has_file, path = text.partition("=")
    role, has_provider, provider = name.partition(":")
    if not (role and provider and path and has_file and has_provider):
        raise FindingError(f"--review must be ROLE:PROVIDER=FILE, not {text!r}")
    return Review(role, provider, _read_text(Path(path)))


def _read_text(path: Path) -> str:
    with path.open("rb") as stream:
        data = stream.read(_MAX_INPUT_BYTES + 1)
    if len(data) > _MAX_INPUT_BYTES:
        raise FindingError(f"{path} is larger than {_MAX_INPUT_BYTES} bytes")
    return data.decode("utf-8")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="findings", description="The life of a review finding.")
    parser.add_argument("--config", type=Path, help="settings to use instead of the user's findings.yaml")
    commands = parser.add_subparsers(dest="command", required=True)
    reviewers = commands.add_parser("reviewers", help="which reviewers a change needs, and why")
    settle = commands.add_parser("settle", help="confirm the findings of a commit and decide")
    plan = commands.add_parser("plan", help="ask another provider about a risky plan")
    answer = commands.add_parser("answer", help="close a finding for good, with a reason")
    scores = commands.add_parser("scores", help="confirmed against rejected findings of each reviewer")
    for command in (reviewers, settle):
        command.add_argument("--base", required=True, help="the branch the change goes to")
        command.add_argument("--commit", default="HEAD")
    for command in (reviewers, settle, plan):
        command.add_argument("--repository", type=Path, default=Path())
        command.add_argument("--risk", choices=RISKS, default="medium")
    for command in (settle, plan, answer):
        command.add_argument("--request", required=True)
    settle.add_argument("--requirement", type=Path, help="text file of the request")
    settle.add_argument("--review", action="append", required=True, metavar="ROLE:PROVIDER=FILE")
    plan.add_argument("--plan", type=Path, required=True, help="text file of the plan")
    plan.add_argument("--area", action="append", default=[], help="path the plan will change")
    plan.add_argument("--author", default="", help="provider that wrote the plan")
    answer.add_argument("--finding", required=True, help="id shown by settle")
    answer.add_argument("--by", required=True, help="who decided")
    answer.add_argument("--reason", required=True)
    scores.add_argument("--days", type=int, default=30)
    return parser
