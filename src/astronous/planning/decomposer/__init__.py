"""Splits a broad request into small, ordered slices that each carry a checkable done criterion.

It validates and orders a plan that was already cut; it never calls an agent and never edits the queue.
"""

from astronous.planning.decomposer.cli import main
from astronous.planning.decomposer.model import Decision, QueueTask, Request, Task
from astronous.planning.decomposer.planner import decompose
from astronous.planning.decomposer.request import parse_request
from astronous.planning.decomposer.settings import Settings, build_settings, load_settings

__all__ = [
    "Decision",
    "QueueTask",
    "Request",
    "Settings",
    "Task",
    "build_settings",
    "decompose",
    "load_settings",
    "main",
    "parse_request",
]
