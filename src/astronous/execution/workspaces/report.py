"""Turns the pool's records into text for a person."""

from collections import Counter
from collections.abc import Collection, Mapping

from astronous.execution.workspaces.model import Copy, Start, State, Template
from astronous.execution.workspaces.savings import Savings, Waited

_UNITS = (("GB", 1024**3), ("MB", 1024**2), ("KB", 1024))


def describe(copies: Collection[Copy], templates: Mapping[str, Template], savings: Savings) -> str:
    """Return one paragraph per project, then every copy a person must look at."""
    owners = {copy.project for copy in copies} | {item.project for item in templates.values()} | set(savings)
    projects = sorted(owners - {""})
    blocks = [_project(name, copies, templates, savings.get(name, {})) for name in projects]
    kept = [
        f"kept {copy.id} ({copy.holder or 'unknown holder'}): {copy.reason}"
        for copy in copies
        if copy.state is State.KEPT
    ]
    return "\n".join([*blocks, *kept]) or "the pool is empty; run `warm`"


def _project(
    name: str, copies: Collection[Copy], templates: Mapping[str, Template], waited: Mapping[Start, Waited]
) -> str:
    counts = Counter(copy.state for copy in copies if copy.project == name)
    lines = [
        f"{name}: "
        + (", ".join(f"{counts[state]} {state}" for state in State if counts[state]) or "no copies")
    ]
    for item in sorted(templates.values(), key=lambda item: (-item.current_at, item.key)):
        if item.project == name:
            sharing = "copies share it" if item.shares else "each copy takes as much again"
            lines.append(
                f"  template {item.key[:12]}: prepared in {item.seconds:.1f} s, {_size(item.bytes)}, {sharing}"
            )
    for start, total in sorted(waited.items()):
        pool_time = f"{total.average:.2f} s on average"
        lines.append(
            f"  started {start} {total.starts} times: {pool_time}, {total.without_pool / total.starts:.2f} s without the pool"
        )
    if waited:
        lines.append(f"  saved {sum(item.saved for item in waited.values()):.1f} s of waiting")
    return "\n".join(lines)


def _size(count: int) -> str:
    return next((f"{count / unit:.1f} {name}" for name, unit in _UNITS if count >= unit), f"{count} B")
