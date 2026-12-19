"""What exists before a factory starts: a Git remote with a project in it, a configuration and a flow."""

import copy
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from astronous.engine.flow import DEFAULT_FLOW
from tests.e2e.projects import Json, Sample

OWNER = "owner"
AGENTS_PER_MACHINE = 4
_AGENT = Path(__file__).with_name("scripted_agent.py")
_PURPOSES = ("approve_batch", "answer_request", "enable_account", "spend")


def create_remote(root: Path, sample: Sample, remote: Path) -> None:
    source = root / "source"
    for name, text in sample.files.items():
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    git(source, "init", "--quiet", "--initial-branch=main")
    git(source, "add", "--all")
    identity = ("-c", "user.name=Owner", "-c", "user.email=owner@example.com")
    git(source, *identity, "commit", "--quiet", "--message", "chore: start the project")
    git(root, "clone", "--quiet", "--bare", str(source), str(remote))


def configure(
    sample: Sample, remote: Path, script: Path, listen: str, accounts: Sequence[str], machines: Sequence[str]
) -> Json:
    """Describe one project whose agents play `script`. Leases and pauses are short; the rest is ordinary."""
    for name in accounts:
        (script.parent / name).mkdir()
    adapter = {
        "start": [sys.executable, "-B", str(_AGENT)],
        "environment": {"SCRIPT_FOLDER": str(script), "AGENT_HOME": "{account_home}"},
        "quota": {"exit": [75], "error_output": "usage limit reached", "pause": "1h"},
    }
    limits = {"agents": AGENTS_PER_MACHINE}
    capacity = {"agent": AGENTS_PER_MACHINE, "cpu": 4, "memory": "2GB"}
    account = {"provider": "provider-a", "enabled": True, "machines": list(machines), "limits": limits}
    project = {"repository": str(remote), "flow": "quick", "gates": dict(sample.roles)}
    return {
        "version": 1,
        "factory": {"listen": listen, "heartbeat": "1s", "lease": "6s"},
        "people": dict.fromkeys(_PURPOSES, [OWNER]),
        "adapters": {"scripted": adapter},
        "providers": {"provider-a": {"adapter": "scripted", "models": ["model-a"], "limits": {"agents": 8}}},
        "accounts": {name: {**account, "home": str(script.parent / name)} for name in accounts},
        "machines": {name: {"capacity": capacity, "reference": True} for name in machines},
        "gates": copy.deepcopy(sample.gates),
        "flows": {"quick": {"extends": "standard", "limits": {"retry_first": "1s", "lease_grace": "1s"}}},
        "projects": {sample.name: project},
    }


def quick_flow() -> str:
    """The packaged flow with the same short pauses, as the text of a file."""
    text = DEFAULT_FLOW.read_text(encoding="utf-8")
    for old, new in (("retry_first: 60s", "retry_first: 1s"), ("lease_grace: 60s", "lease_grace: 1s")):
        text = replace_once(text, old, new)
    return text


def replace_once(text: str, old: str, new: str) -> str:
    if text.count(old) != 1:
        raise AssertionError(f"{old!r} is {text.count(old)} times in the flow, not once")
    return text.replace(old, new)


def git(folder: Path, *arguments: str) -> str:
    command = ["git", "-C", str(folder), *arguments]
    done = subprocess.run(command, check=True, capture_output=True, encoding="utf-8")
    return done.stdout.strip()
