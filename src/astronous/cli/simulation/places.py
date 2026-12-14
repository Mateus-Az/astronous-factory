"""The offers of the real coordinator, for a fleet where every machine is connected and idle."""

from collections.abc import Mapping

from astronous.config.model import Configuration, Project
from astronous.config.rules import parse_model_policy
from astronous.coordinator.capacity import Fleet, MachineStatus, all_limits
from astronous.coordinator.placement import Offers, Task
from astronous.engine.actions import ActionKind
from astronous.engine.facts import Fact
from astronous.engine.flow import Flow


class Places:
    def __init__(self, configuration: Configuration, project: Project) -> None:
        connected = MachineStatus(lease_until=float("inf"))
        fleet = Fleet(configuration, dict.fromkeys(configuration.machines, connected), {}, 0.0)
        policy = parse_model_policy(configuration.rules.get("model_policy", {}))
        self._project = project
        self.limits = {name: limit.value for name, limit in all_limits(fleet).items()}
        self._offers = Offers(fleet, self.limits, policy)
        self._agent_jobs = _agent_jobs(configuration.flows[project.flow])

    def offers(self, job: str, profile: str, used: Mapping[str, int]) -> Fact:
        if job in self._agent_jobs:
            return self._offers.for_agent(Task("", self._project.name, profile, role=job), used)
        return self._offers.for_command(self._project, job, used)


def _agent_jobs(flow: Flow) -> frozenset[str]:
    stages = (stage for subject in flow.subjects.values() for stage in subject.stages.values())
    return frozenset(
        rule.job for stage in stages for rule in stage.rules if rule.do is ActionKind.START_AGENT
    )
