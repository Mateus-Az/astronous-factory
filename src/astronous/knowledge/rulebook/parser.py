"""Declares the commands and their options. Does nothing with them."""

import argparse
from pathlib import Path

from astronous.knowledge.rulebook.model import CHECK_KINDS, DIMENSIONS

DESCRIPTION = """Your own rules and skills for the agents of the factory.

  add "SENTENCE"      a new rule; every agent it fits receives it from its next task on
  import PATH         copy rule files or skill folders in; nothing is run
  list | show NAME    what there is | the text of one, who changed it, when and why
  edit NAME           open it in your editor, or change it with the options of `add`
  on | off NAME       turn it on or off
  undo [NAME]         take back the last change
  explain             the exact text an agent would receive, and why
  try RULE --on PATH  what a rule would block today
  allow NAME          let the command of a rule, or the scripts of a skill, run as they are now
  check               every problem, with file and line

For the factory and its agents: gate (judge a change), read and run (use a skill)."""

_CHECK_HELP = {
    "forbid": "block new lines that fit this regular expression",
    "require": "block a changed file without a line that fits this regular expression",
    "forbid-path": "block changes to these files; repeatable",
    "max-size": 'block a changed file over this size, such as "400 lines" or "200 KB"',
    "command": 'block when this program fails, such as "npm run lint"; no shell reads it',
}


def build_parser(prog: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=prog, description=DESCRIPTION, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--home", type=Path, help="data folder (default: $ASTRONOUS_HOME, or ~/.astronous)")
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument("--json", action="store_true", help="print the answer as JSON")
    author = argparse.ArgumentParser(add_help=False, parents=[shared])
    author.add_argument("--by", metavar="NAME", help="who decides; default: your user name")
    author.add_argument("--why", default="", metavar="TEXT", help="kept with the change")
    _add_changing_commands(commands, author)
    _add_reading_commands(commands, shared)
    _add_factory_commands(commands, shared)
    return parser


def _add_changing_commands(
    commands: "argparse._SubParsersAction[argparse.ArgumentParser]", author: argparse.ArgumentParser
) -> None:
    add = commands.add_parser("add", parents=[author], help="write a rule from one sentence")
    add.add_argument("text", help="what the agent should do")
    add.add_argument("--name", default="", help="default: made from the sentence")
    add.add_argument(
        "--enforce", action="store_true", help="block work that breaks it; finds the check in the sentence"
    )
    edit = commands.add_parser("edit", parents=[author], help="change a rule or a skill")
    edit.add_argument("name")
    edit.add_argument("--text", help="the new sentence")
    for command in (add, edit):
        _add_rule_options(command)
    bring = commands.add_parser(
        "import", parents=[author], help="copy rules and skills from a folder or a file"
    )
    bring.add_argument("source", type=Path)
    bring.add_argument("--replace", action="store_true", help="take the new version of what exists")
    for name, summary in (("on", "turn it on"), ("off", "turn it off")):
        commands.add_parser(name, parents=[author], help=summary).add_argument("name")
    undo = commands.add_parser("undo", parents=[author], help="take back the last change")
    undo.add_argument("name", nargs="?", default="", help="only the last change of this one")
    allow = commands.add_parser(
        "allow", parents=[author], help="let its command or scripts run as they are now"
    )
    allow.add_argument("name")
    _add_project_folder(allow)


def _add_reading_commands(
    commands: "argparse._SubParsersAction[argparse.ArgumentParser]", shared: argparse.ArgumentParser
) -> None:
    commands.add_parser("list", parents=[shared], help="every rule and skill")
    commands.add_parser("show", parents=[shared], help="one rule or skill").add_argument("name")
    _add_project_folder(
        commands.add_parser("check", parents=[shared], help="every problem, with file and line")
    )
    explain = commands.add_parser("explain", parents=[shared], help="what an agent would receive, and why")
    _add_project_folder(explain)
    for name in ("role", "stage", "provider"):
        explain.add_argument(f"--{name}")
    explain.add_argument(
        "--path", action="append", default=[], help="a file or folder of the task; repeatable"
    )
    trial = commands.add_parser("try", parents=[shared], help="what a rule would block today")
    trial.add_argument("name", metavar="RULE")
    trial.add_argument("--on", type=Path, required=True, metavar="PATH", help="a project, or a folder in it")


def _add_factory_commands(
    commands: "argparse._SubParsersAction[argparse.ArgumentParser]", shared: argparse.ArgumentParser
) -> None:
    gate = commands.add_parser("gate", parents=[shared], help="judge what a worktree changed; exit 1 blocks")
    gate.add_argument("--project", required=True)
    gate.add_argument("--folder", type=Path, default=Path(), help="the worktree; default: this folder")
    gate.add_argument("--base", help="the ref to compare with; default: the main branch")
    read = commands.add_parser("read", parents=[shared], help="print a skill, or one of its files")
    read.add_argument("name")
    read.add_argument("file", nargs="?", default="")
    run = commands.add_parser("run", help="run a script of a skill that a person allowed")
    run.add_argument("name")
    run.add_argument("script")
    run.add_argument("arguments", nargs=argparse.REMAINDER)


def _add_rule_options(command: argparse.ArgumentParser) -> None:
    scope = command.add_argument_group("who it is for", "repeatable; an empty value removes it in `edit`")
    for name in DIMENSIONS:
        scope.add_argument(f"--{name}", action="append", metavar=name.upper())
    command.add_argument("--topic", help="of two rules with one topic, only the more specific is used")
    group = command.add_argument_group("what it blocks", "at most one")
    checks = group.add_mutually_exclusive_group()
    for kind in CHECK_KINDS:
        option = kind.replace("_", "-")
        action = "append" if kind == "forbid_path" else "store"
        target = "command_check" if kind == "command" else kind
        checks.add_argument(f"--{option}", dest=target, action=action, help=_CHECK_HELP[option])
    group.add_argument("--timeout", help="seconds the command may take")


def _add_project_folder(command: argparse.ArgumentParser) -> None:
    command.add_argument("--project")
    command.add_argument(
        "--folder",
        type=Path,
        help="a copy of the project, to count the rules it carries and the files it has",
    )
