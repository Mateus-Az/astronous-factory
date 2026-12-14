"""Adds a proposal to `astronous.yaml`, or creates the file. Writes only a result that the real validator accepts.

Two people running `add` at once cannot lose each other's project: the read, the merge and the write happen under one lock.
"""

import os
import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import yaml

from astronous.common.access import make_private
from astronous.common.errors import ConfigError
from astronous.common.files import exclusive_lock, write_text
from astronous.config import load
from astronous.interface.onboarding.errors import OnboardingError
from astronous.interface.onboarding.proposal import Proposal
from astronous.interface.onboarding.render import SECTIONS, render_section

Validator = Callable[[Path], None]
SECRET_NAMES = ("worker", "operator")
CANDIDATE = ".astronous-candidate.yaml"


@dataclass(frozen=True)
class Written:
    path: Path
    created: bool
    secrets: tuple[Path, ...]


@dataclass(frozen=True)
class Machine:
    cpu: int
    memory_gb: int


def validate_file(path: Path) -> None:
    load(path)


def base_text(machine: Machine) -> str:
    """A complete starting configuration. Accounts start disabled: a person enables an account."""
    agents = max(1, min(4, machine.cpu))
    return f"""version: 1

# A first configuration written by `astronous add`. Check every line marked with a low confidence.
factory:
  listen: 127.0.0.1:7410
  limits: {{agents: {agents}}}

people: # the only ones who approve, unblock, enable accounts and spend
  approve_batch: [owner]
  answer_request: [owner]
  enable_account: [owner]
  spend: [owner]

adapters:
  my-agent: # replace with how your agent program starts; no shell reads these arguments
    start: [agent-cli, run, --model, "{{model}}", --prompt-file, "{{input_file}}"]
    input: file

providers:
  provider-a: {{adapter: my-agent, models: [model-large], limits: {{agents: {agents}}}, uses: {{memory: 1GB}}}}

accounts: # an account works only after a person writes `enabled: true`
  account-a: {{provider: provider-a, enabled: false, home: ~/.agent-a, machines: [machine-a], limits: {{agents: {agents}}}}}

machines: # measured on this computer; the factory keeps a quarter of the memory free
  machine-a: {{capacity: {{agent: {agents}, cpu: {machine.cpu}, memory: {machine.memory_gb}GB}}, keep_free: {{memory: 1GB, disk: 5GB}}, reference: true}}
"""


def add_to_file(
    config: Path, proposal: Proposal, machine: Machine, validate: Validator = validate_file
) -> Written:
    """Merge the proposal into the file, or create the file with it.

    Raises:
        OnboardingError: The project or a gate already exists, or a section cannot be extended, or the result is not accepted.
    """
    config.parent.mkdir(parents=True, exist_ok=True)
    with exclusive_lock(config.parent / ".astronous.lock"):
        created = not config.exists()
        text = base_text(machine) if created else config.read_text(encoding="utf-8")
        merged = merge(text, proposal)
        made = _make_secrets(config.parent) if created else ()
        _validate_candidate(config, merged, validate)
        write_text(config, merged)
    return Written(config, created, made)


def merge(text: str, proposal: Proposal) -> str:
    """Return the file text with the proposal added; an existing name is never replaced."""
    loaded = yaml.safe_load(text)
    existing = loaded if isinstance(loaded, dict) else {}
    _refuse_names(existing, proposal)
    merged = text if text.endswith("\n") else text + "\n"
    for section in SECTIONS:
        if proposal.sections.get(section):
            merged = _insert(merged, section, render_section(proposal, section))
    return merged


def _refuse_names(existing: dict[str, object], proposal: Proposal) -> None:
    projects = existing.get("projects")
    if isinstance(projects, dict) and proposal.project in projects:
        raise OnboardingError(f"project {proposal.project!r} already exists; choose another name with --name")
    gates = existing.get("gates")
    taken = [name for name in proposal.gate_names if isinstance(gates, dict) and name in gates]
    if taken:
        raise OnboardingError(f"gate {taken[0]!r} already exists; choose another project name with --name")


def _insert(text: str, section: str, body: list[str]) -> str:
    lines = text.splitlines()
    header = next((i for i, line in enumerate(lines) if re.match(rf"{section}:\s*(#.*)?$", line)), None)
    if header is None:
        if any(line.startswith(f"{section}:") for line in lines):
            raise OnboardingError(
                f"{section} is written on one line; write it as a block so that a project can be added"
            )
        return text + f"\n{section}:\n" + "\n".join(body) + "\n"
    last = header
    for index in range(header + 1, len(lines)):
        line = lines[index]
        if line.strip() and not line[0].isspace() and not line.startswith("#"):
            break
        if line.strip() and line[0].isspace():
            last = index
    lines[last + 1 : last + 1] = body
    return "\n".join(lines) + "\n"


def _make_secrets(home: Path) -> tuple[Path, ...]:
    folder = home / "secrets"
    folder.mkdir(mode=0o700, exist_ok=True)
    made = []
    for name in SECRET_NAMES:
        path = folder / name
        if _create_private(path, secrets.token_urlsafe(32) + "\n"):
            made.append(path)
    return tuple(made)


def _create_private(path: Path, text: str) -> bool:
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return False
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        make_private(path)  # Windows ignores the mode, so the list is set while the file is still empty.
        stream.write(text)
    return True


def _validate_candidate(config: Path, text: str, validate: Validator) -> None:
    candidate = config.parent / CANDIDATE
    try:
        candidate.write_text(text, encoding="utf-8")
        validate(candidate)
    except ConfigError as error:
        raise OnboardingError(f"nothing was written, because the result is not accepted:\n{error}") from error
    finally:
        candidate.unlink(missing_ok=True)
