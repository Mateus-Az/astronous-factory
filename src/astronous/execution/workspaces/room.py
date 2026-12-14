"""Decides what to remove so that something new fits. Data in, answer out; removes nothing itself."""

from collections.abc import Collection, Mapping
from dataclasses import dataclass

from astronous.execution.workspaces.model import Copy, Limits, State, Template


@dataclass(frozen=True)
class Unused:
    """Something no agent uses and that can be made again."""

    id: str
    bytes: int
    used_at: float
    is_template: bool

    @property
    def age_order(self) -> tuple[float, bool, str]:
        return (self.used_at, self.is_template, self.id)


@dataclass(frozen=True)
class Use:
    copies: int
    bytes: int
    free: int


def find_unused(
    copies: Collection[Copy], templates: Mapping[str, Template], protected: Collection[str]
) -> tuple[Unused, ...]:
    """Return ready copies and templates nobody is copying, without the protected keys."""
    copying = {copy.key for copy in copies if copy.state is State.BUILDING} | set(protected)
    ready = [copy for copy in copies if copy.state is State.READY and copy.key not in protected]
    return (
        *(Unused(copy.id, copy.bytes, copy.used_at, is_template=False) for copy in ready),
        *(
            Unused(key, item.bytes, item.used_at, True)
            for key, item in templates.items()
            if key not in copying
        ),
    )


def choose_removals(
    use: Use, needed: Use, limits: Limits, unused: Collection[Unused]
) -> tuple[Unused, ...] | None:
    """Choose the fewest removals, oldest first, after which `needed` fits; None when it cannot.

    `needed.free` is ignored: what a new tree takes from the disk is `needed.bytes`.
    """
    chosen: list[Unused] = []
    copies, size, free = use.copies + needed.copies, use.bytes + needed.bytes, use.free - needed.bytes
    waiting = sorted(unused, key=lambda item: item.age_order, reverse=True)
    while copies > limits.copies or size > limits.disk or free < limits.keep_free:
        if not waiting:
            return None
        item = waiting.pop()
        too_many = copies > limits.copies and not item.is_template
        too_big = item.bytes and (size > limits.disk or free < limits.keep_free)
        if not (too_many or too_big):
            continue  # Removing it would give nothing that is missing.
        chosen.append(item)
        copies -= not item.is_template
        size -= item.bytes
        free += item.bytes
    return tuple(chosen)
