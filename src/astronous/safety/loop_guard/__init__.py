"""Detects an agent that repeats itself or makes no progress, and advises what to do. It never stops anything."""

from astronous.safety.loop_guard.config import Config, load_config
from astronous.safety.loop_guard.guard import LoopGuard
from astronous.safety.loop_guard.model import Action, Event, Kind, Verdict
from astronous.safety.loop_guard.store import StateStore

__all__ = ["Action", "Config", "Event", "Kind", "LoopGuard", "StateStore", "Verdict", "load_config"]
