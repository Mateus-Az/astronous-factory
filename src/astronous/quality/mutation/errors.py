"""Failure raised when the mutation check cannot read the repository."""

from astronous.common.errors import AstronousError


class MutationError(AstronousError):
    """Git or the worktree could not give the changed lines. The message names the command."""
