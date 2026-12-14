"""Errors of onboarding."""

from astronous.common.errors import AstronousError


class OnboardingError(AstronousError):
    """A project cannot be read, the catalog is wrong, or a configuration cannot be written."""
