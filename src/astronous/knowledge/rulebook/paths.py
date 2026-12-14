"""Which path patterns of a rule, a skill or a profile area fit no file of the projects they name.

Pure: the files arrive as paths relative to a project root, and nothing here reads a file or starts a process.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from astronous.knowledge.rulebook.globs import matches


@dataclass(frozen=True)
class ProjectFiles:
    """The files of each project a scope may name, and a copy whose project is not known."""

    by_name: Mapping[str, Sequence[str]] = field(default_factory=dict)
    fallback: Sequence[str] | None = None
    """The files of a folder a person gave, used when no project of the scope is known here."""

    def for_scope(self, named: Sequence[str]) -> Sequence[str] | None:
        """Return the files of the projects a scope names, or of all when it names none. None when none is known."""
        chosen = (
            [self.by_name[name] for name in named if name in self.by_name]
            if named
            else list(self.by_name.values())
        )
        if chosen:
            return tuple(path for files in chosen for path in files)
        return self.fallback


def missing(patterns: Iterable[str], files: Sequence[str]) -> list[str]:
    """Return the patterns that fit none of the files. Both are relative to the project root."""
    return [pattern for pattern in patterns if not any(matches(pattern, path) for path in files)]


def warning(pattern: str) -> str:
    """Say that a pattern fits no file, in the same words for a rule, a skill and a profile area."""
    return f"{pattern!r} matches no file of the project; check where it starts"
