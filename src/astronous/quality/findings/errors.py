"""Errors of the findings module."""

from astronous.common.errors import AstronousError


class FindingError(AstronousError):
    """The round cannot be settled: a review, a commit or an answer is unusable."""


class ProofError(AstronousError):
    """A finding carries no proof that code can check. The message tells the reviewer what is missing."""
