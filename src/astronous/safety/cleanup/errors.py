"""Refusals specific to cleanup. The command line turns them into exit codes."""

from astronous.common.errors import AstronousError


class FactsStaleError(AstronousError):
    """The facts file is missing or old, so nothing may be removed."""


class BusyError(AstronousError):
    """Another cleanup holds the lock."""
