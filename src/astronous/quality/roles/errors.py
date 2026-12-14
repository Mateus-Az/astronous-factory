"""Errors of the roles module."""

from astronous.common.errors import AstronousError


class RoleError(AstronousError):
    """A request names an unknown role or carries a value the module cannot use."""
