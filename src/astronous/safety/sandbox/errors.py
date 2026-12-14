"""Errors of the sandbox."""

from astronous.common.errors import AstronousError


class SandboxError(AstronousError):
    """The command was not started: the task asks for something the sandbox never grants."""


class UnavailableError(SandboxError):
    """No backend on this machine reaches the required level."""
