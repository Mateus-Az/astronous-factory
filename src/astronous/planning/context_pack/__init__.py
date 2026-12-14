"""Builds the context an agent receives for one task, within a hard size limit.

It reads files and git and writes only its own pack; it never calls an agent and never edits a workspace.
"""

from astronous.planning.context_pack.cli import main
from astronous.planning.context_pack.service import PackRequest, build_pack, pack_delta, pack_status
from astronous.planning.context_pack.settings import Settings, build_settings, load_settings
from astronous.planning.context_pack.sources import Runtime

__all__ = [
    "PackRequest",
    "Runtime",
    "Settings",
    "build_pack",
    "build_settings",
    "load_settings",
    "main",
    "pack_delta",
    "pack_status",
]
