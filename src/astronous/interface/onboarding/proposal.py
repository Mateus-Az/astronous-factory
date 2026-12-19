"""The proposal: a tree of configuration lines, each with the reason it was written and a confidence, plus what is still unknown."""

from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class Node:
    """One line of the configuration (a leaf with a value) or a mapping with children."""

    key: str
    value: object = None
    children: tuple["Node", ...] = ()
    reason: str = ""
    confidence: float | None = None


@dataclass(frozen=True)
class Question:
    key: str
    text: str
    flag: str


@dataclass(frozen=True)
class Answers:
    """What the person already said, by flags or by typing. Commands are lists of arguments, never shell text."""

    name: str | None = None
    repository: str | None = None
    base: str | None = None
    commands: Mapping[str, tuple[str, ...]] | None = None


@dataclass(frozen=True)
class Proposal:
    project: str
    notes: tuple[str, ...]
    sections: Mapping[str, tuple[Node, ...]]
    questions: tuple[Question, ...]
    gate_names: tuple[str, ...]

    @property
    def complete(self) -> bool:
        return not self.questions
