"""Reads `astronous.yaml` and the files it points to. Turns text into values; the modules judge them."""

import hashlib
import stat
from datetime import date
from pathlib import Path

from astronous.common.errors import ConfigError
from astronous.config import sections
from astronous.config.checks import Parts, check_parts
from astronous.config.document import Node, read_document
from astronous.config.flows import FlowBuilder
from astronous.config.model import Configuration, Factory, Loaded
from astronous.config.platform import is_open_to_others
from astronous.config.problems import Problems
from astronous.config.reader import Reader
from astronous.config.resolve import resolve
from astronous.config.rules import allowed_moves, parse_rules
from astronous.safety.secrets_gate import Gate as SecretsGate
from astronous.safety.secrets_gate import load_settings

FILE_NAME = "astronous.yaml"
VERSION = 1


def load(path: Path) -> Loaded:
    """Read, complete and check a configuration.

    Raises:
        ConfigError: The file is missing, or it has defects; the message lists all of them, one per line.
    """
    source = _read(path)
    problems = Problems(path.name)
    _refuse_secrets(source, problems)
    document = read_document(source, problems)
    problems.raise_if_any()
    root = Reader(Node(resolve(document, problems), 1), "", problems)
    configuration = _parse(root, path, hashlib.sha256(source.encode()).hexdigest())
    _check_secret_files(root, configuration.factory)
    _check_module_files(root, path.parent, configuration)
    root.close()
    problems.raise_if_any()
    return Loaded(configuration, problems.warnings())


def load_factory(path: Path) -> Factory:
    """Read only the address and the secrets, so that a person can look and pause while the rest is being edited.

    Raises:
        ConfigError: The file is missing, is not YAML, or the `factory` section has a defect.
    """
    problems = Problems(path.name)
    document = read_document(_read(path), problems)
    problems.raise_if_any()
    factory = sections.parse_factory(Reader(document, "", problems).child("factory"), path.parent)
    problems.raise_if_any()
    return factory


def _parse(root: Reader, path: Path, digest: str) -> Configuration:
    version = root.node("version")
    if version is None or version.value != VERSION:
        root.refuse("version", f"must be {VERSION}")
    rules = parse_rules(root.child("rules"))
    people = sections.parse_people(root.child("people"))
    builder = FlowBuilder(root.child("flows"), path.parent, people, allowed_moves(rules))
    machine_names = root.child("machines").chosen_names()
    adapters = sections.parse_adapters(root.child("adapters"))
    parts = Parts(
        adapters=adapters,
        providers=sections.parse_providers(root.child("providers"), adapters),
        accounts=sections.parse_accounts(
            root.child("accounts"), root.child("providers").chosen_names(), machine_names
        ),
        machines=sections.parse_machines(root.child("machines")),
        flows=builder.build(),
        gates=sections.parse_gates(root.child("gates")),
        projects=sections.parse_projects(
            root.child("projects"),
            builder.names(),
            root.child("gates").chosen_names(),
            root.child("accounts").chosen_names(),
        ),
    )
    check_parts(root, parts, path.parent)
    return Configuration(
        path=path,
        hash=digest,
        factory=sections.parse_factory(root.child("factory"), path.parent),
        people=people,
        adapters=adapters,
        providers=parts.providers,
        accounts=parts.accounts,
        machines=parts.machines,
        flows=parts.flows,
        gates=parts.gates,
        projects=parts.projects,
        rules=rules,
    )


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError as error:
        raise ConfigError(f"{path} does not exist; run `astronous init` or pass --config") from error
    except (OSError, UnicodeDecodeError) as error:
        raise ConfigError(f"{path} cannot be read as UTF-8 text: {error}") from error


def _refuse_secrets(source: str, problems: Problems) -> None:
    """Point at the line, never at the value: this message ends up in terminals and logs."""
    gate = SecretsGate(load_settings(), (), date.min)
    for finding in gate.scan_source_lines(problems.file, source.splitlines()):
        if finding.category == "secret":
            problems.add(finding.line, "", "looks like a secret; keep it in a file and write its path here")


def _check_secret_files(root: Reader, factory: Factory) -> None:
    entry = root.child("factory").child("secrets")
    for key, path in (("worker", factory.worker_secret), ("operator", factory.operator_secret)):
        try:
            found = path.stat()
        except OSError:
            entry.refuse(key, f"{path} does not exist; `astronous init` creates it")
            continue
        if not stat.S_ISREG(found.st_mode) or found.st_size == 0:
            entry.refuse(key, f"{path} must be a file with the secret in it")
        elif is_open_to_others(found.st_mode):
            entry.refuse(key, f"{path} can be read by other users; run: chmod 600 {path}")


def _check_module_files(root: Reader, folder: Path, configuration: Configuration) -> None:
    """Two places for one setting would mean that nobody knows which one counts."""
    rules = root.child("rules")
    for module in configuration.rules:
        if (folder / "config" / f"{module}.yaml").exists():
            rules.refuse(module, f"config/{module}.yaml exists too; keep the settings in one of them")
