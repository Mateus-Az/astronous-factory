"""Collects every defect of a configuration, with its line, so that a person fixes them in one pass."""

import difflib
from collections.abc import Iterable
from dataclasses import dataclass, field

from astronous.common.errors import ConfigError


@dataclass
class Problems:
    file: str
    """Name shown in front of each line number."""
    found: list[tuple[int, str]] = field(default_factory=list)
    paths: set[str] = field(default_factory=set)
    """Where a defect was found."""
    warned: list[tuple[int, str]] = field(default_factory=list)

    def add(self, line: int, path: str, defect: str) -> None:
        self.paths.add(path)
        self.found.append((line, self._text(line, path, defect)))

    def warn(self, line: int, path: str, defect: str) -> None:
        self.warned.append((line, self._text(line, path, defect)))

    def warnings(self) -> tuple[str, ...]:
        return _in_order(self.warned)

    def raise_if_any(self) -> None:
        """Raise one `ConfigError` that holds every problem, one per line, in file order."""
        if self.found:
            raise ConfigError("\n".join(_in_order(self.found)))

    def _text(self, line: int, path: str, defect: str) -> str:
        return f"{self.file}:{line}: {path}: {defect}" if path else f"{self.file}:{line}: {defect}"


def _in_order(entries: Iterable[tuple[int, str]]) -> tuple[str, ...]:
    return tuple(text for _, text in sorted(set(entries)))


def unknown(kind: str, name: str, known: Iterable[str]) -> str:
    """Say that a name does not exist, suggest the closest one and list the rest."""
    names = sorted(known)
    close = difflib.get_close_matches(name, names, n=1)
    suggestion = f'; did you mean "{close[0]}"?' if close else "."
    return f'unknown {kind} "{name}"{suggestion} Known: {", ".join(names) or "none"}'
