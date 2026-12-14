"""Splits the arguments of a Unix command into options and operands, given which options take a value."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class OptionSyntax:
    valued: str = ""
    """Letters of the short options that take a value, attached (`-n5`) or as the next word."""

    attached: str = ""
    """Letters of the short options whose value, if any, is only ever attached (`-i.bak`)."""

    valued_long: frozenset[str] = frozenset()
    """Long options whose value may be the next word."""


@dataclass(frozen=True)
class Option:
    name: str
    value: str | None
    words: int
    """How many words the option and its value take."""


@dataclass(frozen=True)
class Arguments:
    options: tuple[Option, ...]
    operands: tuple[str, ...]

    def has(self, *names: str) -> bool:
        return any(option.name in names for option in self.options)

    def values(self, *names: str) -> list[str]:
        return [option.value for option in self.options if option.name in names and option.value is not None]


def is_option(word: str) -> bool:
    return len(word) > 1 and word[0] == "-"


def read_option(words: Sequence[str], index: int, syntax: OptionSyntax) -> Option:
    """Read the option at `index`. A cluster such as `-xn 5` is named by its first option that takes a value."""
    word = words[index]
    following = words[index + 1] if index + 1 < len(words) else None
    if word.startswith("--"):
        name, equals, value = word.partition("=")
        if equals:
            return Option(name, value, 1)
        return Option(name, following, 2) if name in syntax.valued_long else Option(name, None, 1)
    for position, letter in enumerate(word[1:], 2):
        if letter in syntax.attached:
            return Option(f"-{letter}", word[position:], 1)
        if letter in syntax.valued:
            rest = word[position:]
            return Option(f"-{letter}", rest, 1) if rest else Option(f"-{letter}", following, 2)
    return Option(word, None, 1)


def split_arguments(args: Sequence[str], syntax: OptionSyntax) -> Arguments:
    options: list[Option] = []
    operands: list[str] = []
    index = 0
    while index < len(args):
        if args[index] == "--":
            operands += args[index + 1 :]
            break
        if is_option(args[index]):
            options.append(read_option(args, index, syntax))
            index += options[-1].words
        else:
            operands.append(args[index])
            index += 1
    return Arguments(tuple(options), tuple(operands))
