"""Command line of the roles module: list, check, assemble and validate. All file and process access is here."""

import argparse
import json
import os
import secrets
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any

import yaml

from astronous.common.errors import AstronousError
from astronous.common.files import write_json
from astronous.quality.roles.config import RolesConfig, load_config
from astronous.quality.roles.contracts import Expectations, validate_output
from astronous.quality.roles.errors import RoleError
from astronous.quality.roles.prompt import assemble
from astronous.quality.roles.request import request_from_mapping
from astronous.quality.roles.texts import check_texts, find_text, load_texts
from astronous.quality.roles.vocabulary import VERDICTS

USAGE_ERROR_CODE = 2


def main(argv: Sequence[str] | None = None, environ: Mapping[str, str] = os.environ) -> int:
    """Run one command and print its JSON result.

    Exit codes: `validate` uses 0 approve or ready, 1 changes, escalate or blocked, 3 doubt or invalid;
    `check` uses 0 or 1; any command exits with 2 when its input cannot be used.
    """
    arguments = _parser().parse_args(argv)
    try:
        result, code = _COMMANDS[arguments.command](arguments, load_config(arguments.config, environ))
    except (AstronousError, OSError, ValueError, yaml.YAMLError) as error:
        result, code = {"error": str(error)}, USAGE_ERROR_CODE
    if arguments.output and code != USAGE_ERROR_CODE:
        write_json(arguments.output, result)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return code


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="roles", description=__doc__)
    parser.add_argument("--config", type=Path, help="roles configuration to merge over the defaults")
    parser.add_argument("--output", type=Path, help="also write the JSON result here, atomically")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="roles, tools, verdicts and where each text comes from")
    check = commands.add_parser("check", help="check the role texts")
    check.add_argument("--texts-dir", type=Path)
    build = commands.add_parser("assemble", help="build the prompt of a role for a round")
    build.add_argument("--input", type=Path, required=True, help="request as JSON or YAML")
    build.add_argument("--texts-dir", type=Path)
    validate = commands.add_parser("validate", help="extract and validate a verdict")
    validate.add_argument("--role", required=True)
    validate.add_argument("--input", type=Path, required=True, help="raw agent output")
    validate.add_argument("--image-count", type=int)
    validate.add_argument("--tip-sha", default="")
    validate.add_argument("--required-scenes", default="", help="comma-separated scene names")
    return parser


def _list(arguments: argparse.Namespace, config: RolesConfig) -> tuple[Any, int]:
    rows = []
    for role in config.roles.values():
        _, origin = find_text(role, config)
        rows.append(
            {
                "role": role.name,
                "aliases": list(role.aliases),
                "read_only": role.read_only,
                "tools": list(config.tools_for(role)),
                "verdicts": list(VERDICTS[role.contract]),
                "text_from": origin,
            }
        )
    return rows, 0


def _check(arguments: argparse.Namespace, config: RolesConfig) -> tuple[Any, int]:
    report = check_texts(config, arguments.texts_dir)
    return {
        "ok": report.ok,
        "roles": list(report.roles),
        "errors": list(report.errors),
    }, 0 if report.ok else 1


def _assemble(arguments: argparse.Namespace, config: RolesConfig) -> tuple[Any, int]:
    data = yaml.safe_load(arguments.input.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise RoleError(f"{arguments.input} must hold one mapping")
    if data.get("diff_path") and not data.get("diff_text"):
        data["diff_text"] = Path(str(data["diff_path"])).read_text(encoding="utf-8")
    request = request_from_mapping(data)
    texts = load_texts(config.role(request.role), config, arguments.texts_dir)
    result = assemble(config, request, texts, lambda: secrets.token_hex(8))
    return asdict(result), 0


def _validate(arguments: argparse.Namespace, config: RolesConfig) -> tuple[Any, int]:
    scenes = tuple(name for name in arguments.required_scenes.split(",") if name)
    expectations = Expectations(arguments.image_count, arguments.tip_sha, scenes)
    result = validate_output(
        config, arguments.role, arguments.input.read_text(encoding="utf-8"), expectations
    )
    payload = {"valid": result.valid, "errors": list(result.errors), "exit_code": result.exit_code}
    return {**payload, "normalized": result.normalized}, result.exit_code


_COMMANDS = {"list": _list, "check": _check, "assemble": _assemble, "validate": _validate}
