"""Warns when two live branches change the same function or pull in opposite directions, before they merge.

It only reads: it never edits a worktree, merges, sends a message or asks a language model.
"""

from astronous.quality.collision.cli import main, parse_branches
from astronous.quality.collision.model import BASE, Branch, Collision, Report, Unchecked
from astronous.quality.collision.notices import Notice, NoticePlan, plan_notices
from astronous.quality.collision.scan import scan
from astronous.quality.collision.settings import Settings, build_settings, load_settings

__all__ = [
    "BASE",
    "Branch",
    "Collision",
    "Notice",
    "NoticePlan",
    "Report",
    "Settings",
    "Unchecked",
    "build_settings",
    "load_settings",
    "main",
    "parse_branches",
    "plan_notices",
    "scan",
]
