"""Runs the simulated clock until every request ended or nothing more can happen, and tells what was decided."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import partial

from astronous.cli.context import Answer
from astronous.cli.simulation.population import Population
from astronous.cli.simulation.world import World
from astronous.common.errors import ConfigError
from astronous.config.model import Configuration
from astronous.config.problems import unknown
from astronous.coordinator.fairness import Candidate
from astronous.coordinator.planning import Due, decide_in_order, in_turn
from astronous.engine.actions import Action, ActionKind
from astronous.engine.facts import OFFERS
from astronous.engine.flow import Flow
from astronous.engine.situation import required_facts
from astronous.engine.subjects import Subject

START = 1_000_000.0
"""Any moment will do; 0 would mean "never" to the engine."""
MOST_STEPS = 20_000


@dataclass(frozen=True)
class Decision:
    at: float
    action: Action

    def to_json(self) -> dict[str, object]:
        action = self.action
        return {
            "at_s": self.at,
            "subject": action.subject,
            "rule": action.rule,
            "action": str(action.kind),
            "job": str(action.arguments.get("job", "")),
            "to": action.to,
            "place": _place(action),
            "reason": action.reason,
        }

    def to_text(self) -> str:
        action = self.action
        what = "" if action.kind is ActionKind.MOVE else " ".join(filter(None, (action.kind, _job(action))))
        target = f"-> {action.to}" if action.to else ""
        place = f"on {_place(action)}" if _place(action) else ""
        line = " ".join(filter(None, (what, target, place)))
        return f"{_clock(self.at)}  {action.subject:<14} {action.rule:<5} {line}  ({action.reason})"


def run_simulation(
    configuration: Configuration, project_name: str, count: int, failing: str | None
) -> Answer:
    """Decide everything for `count` requests of a project.

    Raises:
        ConfigError: The project does not exist.
    """
    if project_name not in configuration.projects:
        raise ConfigError(unknown("project", project_name, configuration.projects))
    project = configuration.projects[project_name]
    flow = configuration.flows[project.flow]
    population = Population(flow, project, count, START)
    decisions, waits = _run(flow, World(configuration, project, population, failing or ""))
    return _report(flow, population, decisions, waits)


def _run(flow: Flow, world: World) -> tuple[list[Decision], list[Action]]:
    now, decisions = START, []
    for _ in range(MOST_STEPS):
        world.finish(now)
        actions = _decide(flow, world, now)
        orders = [action for action in actions if action.kind is not ActionKind.WAIT]
        for action in orders:
            world.perform(action, now)
            decisions.append(Decision(now - START, action))
        if orders:
            continue
        following = world.next_end()
        if following is None:
            return decisions, actions
        now = min([following, *(action.check_at for action in actions if action.check_at > now)])
    raise ConfigError(f"the simulation did not end after {MOST_STEPS} steps; the flow repeats itself")


def _decide(flow: Flow, world: World, now: float) -> list[Action]:
    """Decide the way the coordinator does: one subject after the other, each start counted before the next."""
    state = world.state()
    keys = {key for subject in state.subjects for key in required_facts(flow, subject)}
    facts = world.facts((key for key in keys if not key.startswith(f"{OFFERS}/")), now)
    dues = in_turn(
        [Due(subject, flow, _candidate(flow, subject)) for subject in state.subjects], state.reserved, {}
    )
    decisions = decide_in_order(
        dues, facts | world.limits(now), partial(world.offer, now), state.reserved, now
    )
    return [action for decision in decisions for action in decision.actions]


def _candidate(flow: Flow, subject: Subject) -> Candidate:
    waits_for_start = subject.stage == flow.subjects[subject.kind].initial
    return Candidate(
        subject.key,
        subject.repository,
        subject.since,
        returned=subject.round > 1,
        in_progress=not waits_for_start,
    )


def _report(
    flow: Flow, population: Population, decisions: Sequence[Decision], waits: Sequence[Action]
) -> Answer:
    requests = [subject for subject in population.all() if subject.kind == "request"]
    ended = {subject.key: subject.stage for subject in requests if flow.stage(subject).ended}
    waiting = {wait.subject: wait.reason for wait in waits if wait.subject.startswith("request/")}
    seconds = decisions[-1].at if decisions else 0.0
    lines = [decision.to_text() for decision in decisions]
    lines += [f"stopped   {subject}: {reason}" for subject, reason in sorted(waiting.items())]
    lines.append(
        f"{len(ended)} of {len(requests)} request(s) ended after {len(decisions)} decisions, "
        f"{_clock(seconds)} of simulated time. The times are assumed, not a forecast; nothing was started."
    )
    data = {
        "ended": ended,
        "waiting": waiting,
        "simulated_s": seconds,
        "decisions": [decision.to_json() for decision in decisions],
    }
    return Answer(data, "\n".join(lines))


def _job(action: Action) -> str:
    return " ".join(str(action.arguments[key]) for key in ("job", "item") if action.arguments.get(key))


def _place(action: Action) -> str:
    offer = action.arguments.get("offer")
    return str(offer["id"]) if isinstance(offer, Mapping) else ""


def _clock(seconds: float) -> str:
    minutes, rest = divmod(int(seconds), 60)
    return f"{minutes // 60:02}:{minutes % 60:02}:{rest:02}"
