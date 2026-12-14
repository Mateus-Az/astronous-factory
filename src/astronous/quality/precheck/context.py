"""What every rule receives."""

from dataclasses import dataclass

from astronous.quality.precheck.changes import Changes
from astronous.quality.precheck.config import Config


@dataclass(frozen=True)
class Context:
    """`requested_tests` is the selection the caller plans to run; `None` means the caller did not say."""

    changes: Changes
    config: Config
    requested_tests: frozenset[str] | None
    areas: tuple[str, ...] = ()
    """What the request said that it changes."""
