"""The configuration in use, with the settings of the libraries already read from it. Replaced whole by a reload."""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from astronous.config.model import Configuration
from astronous.config.rules import parse_model_policy
from astronous.coordinator.ledger import Ledger, with_reworks
from astronous.engine.actions import ActionKind
from astronous.engine.flow import WATCHING, Flow
from astronous.engine.state.settings import Settings
from astronous.engine.state.settings import parse_settings as parse_state
from astronous.quality.merge_train.settings import Settings as TrainSettings
from astronous.quality.merge_train.settings import parse_settings as parse_train
from astronous.routing.model_policy import Policy

_OF_A_PROJECT = ("repository", "flow")
"""What is watched once per project, under its name."""


@dataclass(frozen=True)
class Active:
    configuration: Configuration
    flows: Mapping[str, Flow]
    """Project to the flow a person activated, which may be older than the one in the file."""
    states: Mapping[str, Settings]
    policy: Policy
    train: TrainSettings
    command_jobs: frozenset[tuple[str, str]]
    """Project and flow job of the jobs that run commands instead of an agent."""

    @property
    def ledger(self) -> Ledger:
        return Ledger(self.configuration, self.flows, self.states)

    def project_of(self, watched: str) -> str:
        """Return the project whose flow watches something that is not a request or a batch; empty when none does."""
        kind, _, name = watched.partition("/")
        if kind in _OF_A_PROJECT:
            return name
        # LIMIT: machines and accounts follow the flow of the first project that watches them.
        return next((project for project, flow in sorted(self.flows.items()) if kind in flow.subjects), "")

    def watched(self) -> list[str]:
        """Return the keys of everything the active flows watch."""
        configuration = self.configuration
        names = {"machine": configuration.machines, "account": configuration.accounts}
        found = {
            f"{kind}/{name}"
            for flow in self.flows.values()
            for kind, subject_flow in flow.subjects.items()
            if WATCHING in subject_flow.stages
            for name in names.get(kind, ())
        }
        found |= {
            f"{kind}/{name}"
            for name, flow in self.flows.items()
            for kind in _OF_A_PROJECT
            if kind in flow.subjects
        }
        return sorted(found)


def activate(configuration: Configuration, flows: Mapping[str, Flow], home: Path) -> Active:
    """Prepare a configuration for use.

    Raises:
        ConfigError: A module refuses its settings.
    """
    rules = configuration.rules
    state = parse_state(rules.get("state", {}))
    # The planner needs no clone; the option is only required by the command line of `merge_train`.
    train = parse_train({"repository": ".", **rules.get("merge_train", {})}, home)
    return Active(
        configuration=configuration,
        flows=flows,
        states={project: with_reworks(state, flow) for project, flow in flows.items()},
        policy=parse_model_policy(rules.get("model_policy", {})),
        train=train,
        command_jobs=frozenset(
            (project, rule.job)
            for project, flow in flows.items()
            for subject_flow in flow.subjects.values()
            for stage in subject_flow.stages.values()
            for rule in stage.rules
            if rule.do is ActionKind.RUN
        ),
    )
