"""Errors the factory raises on purpose; anything else is a bug."""


class AstronousError(Exception):
    """Base of every expected failure. The message says what happened and how to fix it."""


class ConfigError(AstronousError):
    """The configuration is missing, malformed or contradictory."""


class StateError(AstronousError):
    """Stored state is corrupt, or a transition is not allowed."""


class AdapterError(AstronousError):
    """An external program could not be started, observed or stopped."""
