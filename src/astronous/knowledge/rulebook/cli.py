"""The `rulebook` command line: parses, calls a use case and prints. Holds no rule of its own.

Exit codes: 0 done, 1 refused or blocked, 2 wrong usage, or a gate that could not give an answer. `run` ends as its
script did.
"""

import argparse
import getpass
import json
import os
import sys
from collections.abc import Mapping, Sequence

from astronous.common import paths
from astronous.common.clock import Clock, system_clock
from astronous.common.errors import AstronousError
from astronous.knowledge.rulebook import commands
from astronous.knowledge.rulebook.commands import Context
from astronous.knowledge.rulebook.history import Author
from astronous.knowledge.rulebook.model import RulebookError
from astronous.knowledge.rulebook.parser import build_parser
from astronous.knowledge.rulebook.wiring import OwnerRules

_AGENT_VARIABLES = ("ASTRONOUS_OUTPUT", "ASTRONOUS_TASK")
"""The factory sets these in the environment of an agent."""


def main(
    argv: Sequence[str] | None = None,
    clock: Clock = system_clock,
    environ: Mapping[str, str] = os.environ,
    prog: str = "rulebook",
) -> int:
    """Run one command and return its exit code."""
    options = build_parser(prog).parse_args(argv)
    try:
        _refuse_agents(options.command, environ)
        answer = commands.COMMANDS[options.command](_context(options, clock, environ))
    except (AstronousError, OSError) as error:
        print(f"{prog}: {error}", file=sys.stderr)
        return commands.NO_ANSWER if options.command == "gate" else commands.BLOCKED
    except KeyboardInterrupt:
        return 130
    print(
        json.dumps(answer.data, ensure_ascii=False, indent=2)
        if getattr(options, "json", False)
        else answer.text
    )
    return answer.code


def _refuse_agents(command: str, environ: Mapping[str, str]) -> None:
    if command in commands.PERSON_ONLY and any(environ.get(name) for name in _AGENT_VARIABLES):
        raise RulebookError(
            f"`{command}` is for a person; an agent says in its answer which rule it would change"
        )


def _who(options: argparse.Namespace) -> str:
    """Name the person of a command that changes a rule. The others run where the system may not know the user."""
    if options.command not in commands.PERSON_ONLY:
        return ""
    return getattr(options, "by", None) or getpass.getuser()


def _context(options: argparse.Namespace, clock: Clock, environ: Mapping[str, str]) -> Context:
    home = (options.home or paths.home(environ)).absolute()
    return Context(
        home=home,
        owner=OwnerRules(home, clock=clock),
        options=options,
        author=Author(_who(options), getattr(options, "why", "")),
        editor=environ.get("VISUAL") or environ.get("EDITOR") or "",
    )
