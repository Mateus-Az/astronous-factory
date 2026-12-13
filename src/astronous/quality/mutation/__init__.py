"""Mutation check: break the lines a change added and require the tests to notice.

Deliberately does not pick the test command or decide what a surviving mutation means for a request.
"""

from astronous.quality.mutation.cli import main
from astronous.quality.mutation.config import MutationConfig, build_config, merge_settings
from astronous.quality.mutation.report import Report
from astronous.quality.mutation.runner import discover, run

__all__ = ["MutationConfig", "Report", "build_config", "discover", "main", "merge_settings", "run"]
