"""Search for the first stack position that fails. Position 0 is the base; position n is the stack up to branch n."""

from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class Span:
    passing: int
    """Last position seen passing; -1 before the base itself was run."""
    failing: int

    @property
    def is_narrowed(self) -> bool:
        return self.failing - self.passing == 1


def whole_stack(size: int) -> Span:
    """Start below the base, so that the first branch is only blamed after the base was seen passing."""
    return Span(passing=-1, failing=size)


def choose_cuts(span: Span, width: int) -> tuple[int, ...]:
    """Split the span evenly into at most `width` positions, to be run at the same time."""
    gap = span.failing - span.passing
    count = min(width, gap - 1)
    return tuple(span.passing + gap * (index + 1) // (count + 1) for index in range(count))


def narrow(span: Span, failed: Mapping[int, bool]) -> Span:
    """Keep the first failing cut and the last passing one before it."""
    failing = min((cut for cut, bad in failed.items() if bad), default=span.failing)
    passing = max((cut for cut, bad in failed.items() if not bad and cut < failing), default=span.passing)
    return Span(passing, failing)
