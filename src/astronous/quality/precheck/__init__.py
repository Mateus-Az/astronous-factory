"""Static checks that take seconds, run before a build that takes minutes."""

from astronous.quality.precheck.cli import main
from astronous.quality.precheck.config import Config, build_config, load_config
from astronous.quality.precheck.model import Outcome, Request, Verdict
from astronous.quality.precheck.runner import is_current, run

__all__ = [
    "Config",
    "Outcome",
    "Request",
    "Verdict",
    "build_config",
    "is_current",
    "load_config",
    "main",
    "run",
]
