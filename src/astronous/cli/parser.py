"""Declares the commands and their options. Does nothing with them."""

import argparse
from pathlib import Path
from typing import TypeAlias

from astronous.cli.forwarded import FORWARDED

_Commands: TypeAlias = "argparse._SubParsersAction[argparse.ArgumentParser]"

PAUSABLE = ("account", "machine", "project")
FAILABLE = ("gate", "reviewer", "tests", "evidence")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="astronous",
        description="Runs many coding agents as one software factory. Data lives in $ASTRONOUS_HOME (~/.astronous).",
        allow_abbrev=False,
    )
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    _add_local_commands(commands)
    _add_request_commands(commands)
    _add_operation_commands(commands)
    for name, command in FORWARDED.items():
        # `main` hands these over before it parses; here they only appear in the help.
        commands.add_parser(name, help=command.summary, add_help=False)
    return parser


def _add_local_commands(commands: _Commands) -> None:
    _add(commands, "init", "create astronous.yaml and its secrets; nothing that exists is replaced")
    validate = _add(commands, "validate", "check the configuration and list every problem with its line")
    validate.add_argument("file", nargs="?", type=Path, help="default: $ASTRONOUS_HOME/astronous.yaml")
    _add(commands, "start", "run the coordinator until it is interrupted")
    worker = _add(commands, "worker", "run the worker of one machine until it is interrupted")
    worker.add_argument("machine", help="its name in astronous.yaml")
    worker.add_argument("--url", help="where the coordinator listens; default: the `listen` of this home")
    worker.add_argument("--secret", type=Path, metavar="FILE", help="default: $ASTRONOUS_HOME/secrets/worker")
    simulate = _add(
        commands, "simulate", "show every decision for pretend requests; no agent and no process starts"
    )
    simulate.add_argument("project")
    simulate.add_argument("--requests", type=_positive, default=3, metavar="N")
    simulate.add_argument("--fail", choices=FAILABLE, help="make the first result of this job a bad one")


def _add_request_commands(commands: _Commands) -> None:
    submit = _add(commands, "submit", "send a request")
    submit.add_argument("project")
    submit.add_argument("title")
    submit.add_argument("--text", default="", help="all of it; default: the title; `-` reads standard input")
    submit.add_argument(
        "--done-when",
        action="append",
        required=True,
        metavar="TEXT",
        help="how anybody can tell it is ready; repeatable",
    )
    submit.add_argument("--area", action="append", default=[], help="files it may change; repeatable")
    submit.add_argument("--after", action="append", default=[], metavar="ID", help="waits for it; repeatable")
    submit.add_argument("--priority", type=int, default=0, help="higher goes first; default 0")
    submit.add_argument("--risk", default="", help="one of `risk_levels` in rules.model_policy, such as high")
    submit.add_argument("--hold", action="store_true", help="park it, so that it starts only once released")
    submit.add_argument("--id", help="its name; sending the same one again never makes a second request")
    submit.add_argument(
        "--attach",
        action="append",
        default=[],
        type=Path,
        metavar="FILE",
        help="its agents get it; repeatable",
    )
    edit = _add(commands, "edit", "change a queued request whose work has not started")
    edit.add_argument("request")
    edit.add_argument("--text", help="replaces all of it; `-` reads standard input")
    edit.add_argument(
        "--done-when", action="append", metavar="TEXT", help="replaces all criteria; repeatable"
    )
    edit.add_argument("--area", action="append", help='replaces all areas; repeatable; "" leaves none')
    edit.add_argument(
        "--after",
        action="append",
        metavar="ID",
        help='replaces what it waits for; repeatable; "" for nothing',
    )
    edit.add_argument("--risk", help='one of `risk_levels` in rules.model_policy; "" leaves none')
    _add_author(edit)
    cancel = _add(commands, "cancel", "give up on a request; its agents are stopped")
    cancel.add_argument("request")
    cancel.add_argument("--reason", required=True)
    hold = _add(commands, "hold", "park a request that has not started, so that it never starts")
    hold.add_argument("request")
    hold.add_argument("--reason", required=True)
    _add_author(hold)
    release = _add(commands, "release", "let a parked request go on to the queue")
    release.add_argument("request")
    _add_author(release)
    note = _add(commands, "note", "tell the agents of a request something learned after sending it")
    note.add_argument("request")
    note.add_argument("text")
    _add_author(note)
    status = _add(commands, "status", "show the factory, or one request")
    status.add_argument("request", nargs="?")
    status.add_argument("--project", help="list its requests")
    status.add_argument("--stage", help="list the requests in this stage")
    why = _add(commands, "why", "explain every decision about a request: rule, facts and reason")
    why.add_argument("request")
    replay = _add(commands, "replay", "decide again from what was recorded about a request, and compare")
    replay.add_argument("request")
    prompt = _add(commands, "prompt", "print the prompt an agent would get now; nothing starts")
    prompt.add_argument("request")
    prompt.add_argument("--role", required=True, help="such as builder, planner or a reviewer role")
    prompt.add_argument("--provider", default="", help="default: the one the model policy takes")
    prompt.add_argument("--sizes", action="store_true", help="print the bytes of each part instead")
    _add(commands, "questions", "list what waits for a person")
    answer = _add(commands, "answer", "answer a question")
    answer.add_argument("question")
    answer.add_argument("answer", help="one of its options, such as approve or reject")
    answer.add_argument(
        "--basis", required=True, help="what `astronous questions` showed; a newer commit refuses it"
    )
    answer.add_argument("--note", help="the reason; after a rejection it reaches the agent")
    _add_author(answer)


def _add_operation_commands(commands: _Commands) -> None:
    pause = _add(
        commands, "pause", "give no new work to an account, a machine or a project; what runs goes on"
    )
    pause.add_argument("kind", choices=PAUSABLE)
    pause.add_argument("name")
    pause.add_argument("--reason", required=True)
    _add_author(pause)
    resume = _add(
        commands,
        "resume",
        "give work again to an account, a machine or a project, whose base is tried again too",
    )
    resume.add_argument("kind", choices=PAUSABLE)
    resume.add_argument("name")
    resume.add_argument("--reason", default="")
    _add_author(resume)
    activate = _add(commands, "activate", "let a changed flow decide, after a reload showed the change")
    activate.add_argument("flow", help="its name in astronous.yaml")
    _add_author(activate)
    _add_author(_add(commands, "reload", "check astronous.yaml again and use it if nothing is wrong"))


def _add(commands: _Commands, name: str, summary: str) -> argparse.ArgumentParser:
    command = commands.add_parser(name, help=summary, description=summary, allow_abbrev=False)
    command.add_argument("--json", action="store_true", help="print the answer as JSON")
    return command


def _add_author(command: argparse.ArgumentParser) -> None:
    command.add_argument("--by", metavar="NAME", help="who decides, as in `people`; default: your user name")


def _positive(text: str) -> int:
    number = int(text)
    if number < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return number
