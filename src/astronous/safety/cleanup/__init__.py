"""Finds orphan processes, merged worktrees and old captures, proves each is safe to remove, then removes only that."""

from astronous.safety.cleanup.audit import Scope
from astronous.safety.cleanup.config import Config, load_config
from astronous.safety.cleanup.context import Context, Services, build_context
from astronous.safety.cleanup.errors import BusyError, FactsStaleError
from astronous.safety.cleanup.model import Audit, Candidate, Execution, Kind, Verdict
from astronous.safety.cleanup.service import Launch, clean_up, list_candidates, register_work

__all__ = [
    "Audit",
    "BusyError",
    "Candidate",
    "Config",
    "Context",
    "Execution",
    "FactsStaleError",
    "Kind",
    "Launch",
    "Scope",
    "Services",
    "Verdict",
    "build_context",
    "clean_up",
    "list_candidates",
    "load_config",
    "register_work",
]
