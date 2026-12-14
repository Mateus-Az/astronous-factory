"""The factory that the load runs use: its configuration, written to a temporary home. Starts nothing."""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from astronous.cli.scaffold import create_home
from astronous.config import Loaded, load

OWNER = "owner"
PLACES_PER_PROJECT = 1.2
"""Limits of projects and accounts add up to a little more than all places, so that machines are what runs out."""
_PURPOSES = ("approve_batch", "answer_request", "enable_account", "spend")


@dataclass(frozen=True)
class Size:
    requests: int = 10_000
    agents: int = 1_000
    machines: int = 20
    projects: int = 20
    accounts: int = 10

    @property
    def agents_per_machine(self) -> int:
        return -(-self.agents // self.machines)


def names(kind: str, count: int) -> list[str]:
    return [f"{kind}-{number:02d}" for number in range(1, count + 1)]


def describe(size: Size, start: list[str], repository: str, environment: dict[str, str]) -> dict[str, Any]:
    """Return the configuration. `repository` may contain `{project}`; times are short because agents are."""
    places = int(size.agents * PLACES_PER_PROJECT)
    machines = names("machine", size.machines)
    check = {"steps": {"check": ["true"]}, "uses": {"cpu": 1}}
    draw = {"steps": {"draw": ["sh", "-c", "git rev-parse HEAD >all.txt"]}, "uses": {"cpu": 1}}
    return {
        "version": 1,
        "factory": {
            "listen": "127.0.0.1:1",
            "heartbeat": "5s",
            "lease": "30s",
            "limits": {"agents": size.agents, "queued_requests": size.requests + 1000},
        },
        "people": {purpose: [OWNER] for purpose in _PURPOSES},
        "adapters": {
            "agent": {
                "start": start,
                "environment": environment,
                "quota": {"exit": [75], "error_output": "limit", "pause": "2h"},
            }
        },
        "providers": {
            "provider-a": {"adapter": "agent", "models": ["model-a"], "limits": {"agents": places}}
        },
        "accounts": {
            name: {
                "provider": "provider-a",
                "enabled": True,
                "home": f"/nonexistent/{name}",
                "machines": list(machines),
                "limits": {"agents": -(-places // size.accounts)},
            }
            for name in names("account", size.accounts)
        },
        "machines": {
            name: {"capacity": {"agent": size.agents_per_machine, "cpu": 16}, "reference": True}
            for name in machines
        },
        "flows": {"quick": {"extends": "standard", "limits": {"retry_first": "2s", "lease_grace": "5s"}}},
        "gates": {"check": check, "pictures": {**draw, "variants": ["all"], "files": "{variant}.txt"}},
        "projects": {
            name: {
                "repository": repository.format(project=name),
                "flow": "quick",
                "gates": {"gate": "check", "tests": "check", "evidence": "pictures"},
                # What is measured is many agents at once, so nothing else may hold a start back.
                "limits": {"agents": -(-places // size.projects), "open_requests": size.requests},
            }
            for name in names("project", size.projects)
        },
    }


def write_home(home: Path, configuration: dict[str, Any], port: int) -> Loaded:
    """Write the configuration with fresh secrets and read it back the way `astronous start` does."""
    configuration["factory"]["listen"] = f"127.0.0.1:{port}"
    create_home(home)
    path = home / "astronous.yaml"
    # Through JSON, because the configuration refuses the aliases YAML writes for a value that appears twice.
    path.write_text(yaml.safe_dump(json.loads(json.dumps(configuration)), sort_keys=False), encoding="utf-8")
    return load(path)
