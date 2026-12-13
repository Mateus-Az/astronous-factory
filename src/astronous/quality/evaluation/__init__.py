"""Evaluation: tell whether a change of model, prompt, rule or policy made the factory better.

Deliberately does not choose the better configuration for anyone or change a routing policy.
"""

from astronous.quality.evaluation.agents import Agent, CommandAgent, ScriptedAgent
from astronous.quality.evaluation.campaign import Campaign, Configuration, Outcome
from astronous.quality.evaluation.cases import load_case, load_cases
from astronous.quality.evaluation.comparison import Comparison, Rules, Verdict, compare, pair_runs
from astronous.quality.evaluation.judge import Agreement, Judge, Judgement, Question
from astronous.quality.evaluation.model import AgentAnswer, Case, Decision, Ending, RunResult, Task
from astronous.quality.evaluation.service import Answer, compare_stored, run
from astronous.quality.evaluation.settings import Settings, load_settings

__all__ = [
    "Agent",
    "AgentAnswer",
    "Agreement",
    "Answer",
    "Campaign",
    "Case",
    "CommandAgent",
    "Comparison",
    "Configuration",
    "Decision",
    "Ending",
    "Judge",
    "Judgement",
    "Outcome",
    "Question",
    "Rules",
    "RunResult",
    "ScriptedAgent",
    "Settings",
    "Task",
    "Verdict",
    "compare",
    "compare_stored",
    "load_case",
    "load_cases",
    "load_settings",
    "pair_runs",
    "run",
]
