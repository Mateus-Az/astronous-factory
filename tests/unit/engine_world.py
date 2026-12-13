"""What the engine tests share: the packaged flow, a fixed time, and how to build an offer and a current fact."""

from typing import Any

from astronous.common.files import read_yaml
from astronous.engine.facts import Binding
from astronous.engine.flow import DEFAULT_FLOW
from astronous.engine.flow_checks import load_flow
from astronous.engine.state.settings import DEFAULTS, Settings, parse_settings
from astronous.engine.subjects import Subject

FLOW = load_flow(DEFAULT_FLOW)
NOW = 1_800_000_000.0


def complete_settings() -> Settings:
    """The packaged request state plus the moves the packaged flow needs, whether or not it has them already."""
    stages = read_yaml(DEFAULTS)["stages"]
    missing = {name: ["cancelled"] for name in ("build", "gate", "review", "tests", "evidence", "rework")}
    missing |= {"queue": ["escalated"], "batch": ["cancelled", "escalated"]}
    for name, targets in missing.items():
        stages[name]["next"] += [target for target in targets if target not in stages[name]["next"]]
    return parse_settings({"stages": stages})


SETTINGS = complete_settings()


def offer(machine: str, account: str = "account-a") -> dict[str, Any]:
    uses = {f"machine:{machine}": 1, f"account:{account}": 1}
    return {"id": f"{machine}/{account}", "machine": machine, "account": account, "uses": uses}


def bound_to(subject: Subject, fact: str) -> str:
    """Return the basis that makes a fact about the subject current."""
    bases = {
        Binding.COMMIT: subject.commit,
        Binding.ROUND: f"r{subject.round}",
        Binding.ENTRY: f"e{subject.entry}",
    }
    bound = FLOW.facts[fact].bound
    return bases.get(bound, "episode-a") if bound else ""
