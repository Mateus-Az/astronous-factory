"""Errors of the loop guard."""

from astronous.common.errors import AstronousError


class EventError(AstronousError):
    """An event sent to the guard is malformed. The message names the field to fix."""
