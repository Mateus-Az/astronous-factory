"""Merge train: groups delivered branches by risk, tests them together, isolates the culprit, stops at approval.

Deliberately does not choose which tests run, and never moves the target branch without a person's name.
"""

from astronous.quality.merge_train.cli import main
from astronous.quality.merge_train.model import Candidate
from astronous.quality.merge_train.runner import CommandRunner, RunRequest, RunResult
from astronous.quality.merge_train.settings import Settings, load_settings, parse_settings
from astronous.quality.merge_train.train import MergeTrain

__all__ = [
    "Candidate",
    "CommandRunner",
    "MergeTrain",
    "RunRequest",
    "RunResult",
    "Settings",
    "load_settings",
    "main",
    "parse_settings",
]
