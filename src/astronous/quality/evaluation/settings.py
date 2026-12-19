"""Reads a campaign file over the defaults and gives each side of the comparison its exact fingerprint."""

import hashlib
import json
import os
import re
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from astronous.common import files, paths
from astronous.common.errors import ConfigError
from astronous.quality.evaluation import process
from astronous.quality.evaluation.agents import (
    Agent,
    CommandAgent,
    ScriptedAgent,
    environment,
    placeholders,
)
from astronous.quality.evaluation.campaign import Campaign, Configuration
from astronous.quality.evaluation.cases import NAME, load_cases
from astronous.quality.evaluation.fields import Fields
from astronous.quality.evaluation.judge import CommandJudge
from astronous.quality.evaluation.trees import Tree, digest

DEFAULTS_FILE = Path(__file__).with_name("defaults.yaml")
MODULE = "evaluation"
MAX_REPETITIONS = 1000
_VERSION_TIMEOUT_S = 30.0

_KEYS = frozenset(
    {"name", "baseline", "candidate", "cases", "repetitions", "smallest_difference", "error_rate"}
    | {"cost_limit", "run_cost_limit", "parallel", "max_unavailable", "ignored_names", "state_dir"}
    | {"answer_instructions", "judge", "judge_trust", "labels"}
)
_PROGRAM_KEYS = frozenset({"command", "files", "pass_environment", "timeout", "version_command"})
_SIDE_KEYS = _PROGRAM_KEYS | {
    "settings",
    "environment",
    "text_field",
    "cost_field",
    "unavailable_exit",
    "scripted",
}
_FOLDER_PATH = re.compile(r"\{folder\}/(.+)")


@dataclass(frozen=True)
class Settings:
    campaign: Campaign
    state_folder: Path
    run_cost_limit: float
    instructions: str
    ignored_names: tuple[str, ...]
    smallest_difference: float
    error_rate: float
    judge: CommandJudge | None
    labels_path: Path
    minimum_labels: int
    minimum_kappa: float


def load_settings(
    path: Path, overrides: Mapping[str, Any], environ: Mapping[str, str] = os.environ
) -> Settings:
    """Read the defaults, the user's `config/evaluation.yaml`, the campaign file and the overrides, in order.

    Raises:
        ConfigError: A file is missing or a value is wrong; the message names the key.
    """
    if not path.is_file():
        raise ConfigError(f"{path} does not exist; `init FOLDER` writes a first campaign")
    merged: dict[str, Any] = {}
    for source in (DEFAULTS_FILE, paths.config_path(MODULE, environ), path):
        layer = Fields(str(source), files.read_yaml(source) or {}, _KEYS)
        merged |= {key: layer.raw(key) for key in _KEYS if layer.has(key)}
    merged |= overrides
    return _build(Fields(str(path), merged, _KEYS), path.resolve(), environ)


def _build(fields: Fields, path: Path, environ: Mapping[str, str]) -> Settings:
    folder = path.parent
    name = fields.text("name", path.stem)
    if not NAME.fullmatch(name):
        raise fields.error("name", "must have lowercase letters, digits, _ and - only")
    instructions = fields.text("answer_instructions")
    trust = Fields(f"{fields.where}.judge_trust", fields.raw("judge_trust"), frozenset({"labels", "kappa"}))
    run_cost_limit = fields.number("run_cost_limit", 0.5)
    campaign = Campaign(
        name=name,
        baseline=_side("baseline", fields, folder, instructions),
        candidate=_side("candidate", fields, folder, instructions),
        cases=load_cases(fields.texts("cases"), folder),
        repetitions=fields.whole("repetitions", 5, maximum=MAX_REPETITIONS),
        cost_limit=fields.number("cost_limit", 5.0),
        parallel=fields.whole("parallel", 4, maximum=256),
        max_unavailable=fields.whole("max_unavailable", 3, maximum=1000),
    )
    _check_campaign(fields, campaign, run_cost_limit)
    return Settings(
        campaign=campaign,
        state_folder=folder / Path(fields.text("state_dir", str(paths.home(environ) / MODULE))).expanduser(),
        run_cost_limit=run_cost_limit,
        instructions=instructions,
        ignored_names=fields.texts("ignored_names"),
        smallest_difference=fields.number("smallest_difference", 0.2, maximum=1.0),
        error_rate=fields.number("error_rate", 0.05, maximum=0.5),
        judge=_judge(fields, folder),
        labels_path=folder / fields.text("labels", "labels.yaml"),
        minimum_labels=trust.whole("labels", 20, maximum=100_000),
        minimum_kappa=trust.number("kappa", 0.6, maximum=1.0),
    )


def _check_campaign(fields: Fields, campaign: Campaign, run_cost_limit: float) -> None:
    if campaign.baseline.fingerprint == campaign.candidate.fingerprint:
        raise ConfigError(
            f"{fields.where}: baseline and candidate are the same configuration; change the candidate, "
            "or list the changed prompt or rule under its `files`"
        )
    if run_cost_limit > campaign.cost_limit:
        raise fields.error("run_cost_limit", "is above cost_limit, so no run could start")
    unsolved = [
        case.name for case in campaign.cases if {item.good for item in case.solutions} != {True, False}
    ]
    scripted = any(isinstance(side.agent, ScriptedAgent) for side in (campaign.baseline, campaign.candidate))
    if scripted and unsolved:
        raise ConfigError(
            f"a scripted side needs a good and a bad solution in every case; {unsolved[0]} lacks one"
        )


def _side(name: str, fields: Fields, folder: Path, instructions: str) -> Configuration:
    if not fields.has(name):
        raise fields.error(name, "is missing; a campaign compares a baseline with a candidate")
    side = Fields(f"{fields.where}.{name}", fields.raw(name), _SIDE_KEYS)
    if side.has("scripted") == side.has("command"):
        raise ConfigError(f"{side.where}: needs either command or scripted")
    if side.has("scripted"):
        return _scripted(name, side)
    agent = _command_agent(side, folder)
    description = _describe_program(side, folder) | {
        "settings": dict(agent.settings),
        "environment": {key: digest(value) for key, value in agent.environment.items()},
        "text_field": agent.text_field,
        "cost_field": agent.cost_field,
        "unavailable_exit": list(agent.unavailable_exit),
        "answer_instructions": digest(instructions),
    }
    return _configuration(name, agent, description)


def _scripted(name: str, side: Fields) -> Configuration:
    script = Fields(f"{side.where}.scripted", side.raw("scripted"), frozenset({"success", "cost", "seed"}))
    agent = ScriptedAgent(
        success=script.number("success", 1.0, above=-1.0, maximum=1.0),
        cost=script.number("cost", 0.0, above=-1.0),
        seed=script.text("seed", ""),
    )
    if agent.success < 0 or agent.cost < 0:
        raise ConfigError(f"{script.where}: success and cost cannot be negative")
    return _configuration(name, agent, {"scripted": vars(agent)})


def _command_agent(side: Fields, folder: Path) -> CommandAgent:
    settings = side.text_by_name("settings")
    exits = side.raw("unavailable_exit") or []
    if not isinstance(exits, list) or not all(isinstance(code, int) and 0 < code < 256 for code in exits):
        raise side.error("unavailable_exit", "must be a list of exit codes from 1 to 255")
    return CommandAgent(
        command=_command(side, {*settings, "folder", "python"}),
        settings=settings,
        environment=side.text_by_name("environment"),
        pass_environment=side.texts("pass_environment", ("PATH", "HOME", "LANG")),
        folder=folder,
        timeout_s=side.duration("timeout", "30m"),
        text_field=side.text("text_field", ""),
        cost_field=side.text("cost_field", "cost"),
        unavailable_exit=tuple(exits),
    )


def _judge(fields: Fields, folder: Path) -> CommandJudge | None:
    if not fields.has("judge"):
        return None
    judge = Fields(f"{fields.where}.judge", fields.raw("judge"), _PROGRAM_KEYS)
    command = _command(judge, {"folder", "python"})
    return CommandJudge(
        command=command,
        identity=_hash(_describe_program(judge, folder)),
        folder=folder,
        pass_environment=judge.texts("pass_environment", ("PATH", "HOME", "LANG")),
        timeout_s=judge.duration("timeout", "5m"),
    )


def _command(fields: Fields, known: set[str]) -> tuple[str, ...]:
    command = fields.command()
    unknown = sorted(placeholders(command) - known)
    if unknown:
        raise fields.error("command", f"{{{unknown[0]}}} has no value; add it under settings")
    return command


def _describe_program(fields: Fields, folder: Path) -> dict[str, Any]:
    """Return what can change the behavior of a program: its words, the files it reads and its version."""
    command = fields.command()
    named = [match[1] for argument in command if (match := _FOLDER_PATH.search(argument))]
    return {
        "command": list(command),
        "files": {
            path: _file_hash(fields, folder / path) for path in sorted({*named, *fields.texts("files")})
        },
        "pass_environment": sorted(fields.texts("pass_environment")),
        "timeout": fields.raw("timeout"),
        "version": _version(fields, folder),
    }


def _file_hash(fields: Fields, path: Path) -> str:
    if path.is_dir():
        return Tree(folder=path).fingerprint()
    if not path.is_file():
        raise fields.error("files", f"{path} does not exist")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _version(fields: Fields, folder: Path) -> str:
    command = fields.texts("version_command")
    if not command:
        return ""
    variables = environment(fields.texts("pass_environment", ("PATH", "HOME", "LANG")))
    ended = process.run(
        process.Program(command, folder, variables, _VERSION_TIMEOUT_S, stop=threading.Event())
    )
    if ended.returncode != 0:
        raise fields.error("version_command", f"failed: {ended.limit or ended.error_output.strip()[-300:]}")
    return ended.output.strip()[:500]


def _configuration(name: str, agent: Agent, description: dict[str, Any]) -> Configuration:
    return Configuration(name, agent, _hash(description), description)


def _hash(description: Mapping[str, Any]) -> str:
    return digest(json.dumps(description, sort_keys=True, ensure_ascii=False))
