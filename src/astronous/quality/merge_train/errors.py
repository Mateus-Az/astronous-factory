"""Failures of the merge train, split by who has to act: a person, or whoever repairs the machine."""

from astronous.common.errors import AdapterError, AstronousError


class MergeTrainError(AstronousError):
    """The batch or the command cannot go on, and no branch is to blame. Running again changes nothing."""


class InfrastructureError(AdapterError):
    """Git, the runner or the machine failed. Nobody leaves the batch; running again resumes it."""
