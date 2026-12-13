"""How to start, watch and stop each kind of agent, or any command, declared as data."""

from astronous.adapters.agent import AgentAdapter
from astronous.adapters.command import COMMAND, CommandAdapter
from astronous.adapters.contract import Adapter, Handle, Observation, StepResult
from astronous.adapters.events import Cause, Pause
from astronous.adapters.model import (
    PLACEHOLDERS,
    AdapterDefinition,
    Assignment,
    InputMode,
    Step,
    parse_definition,
)

__all__ = [
    "COMMAND",
    "PLACEHOLDERS",
    "Adapter",
    "AdapterDefinition",
    "AgentAdapter",
    "Assignment",
    "Cause",
    "CommandAdapter",
    "Handle",
    "InputMode",
    "Observation",
    "Pause",
    "Step",
    "StepResult",
    "parse_definition",
]
