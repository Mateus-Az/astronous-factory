"""Which of two rules about the same subject wins, and when neither does. Pure.

The rule that names more of project, role, stage, path and provider wins; between equals, the one with the deeper path.
Equal on both, for the same work, is a conflict: a person decides it, never the code.
"""

from collections import defaultdict
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass

from astronous.knowledge.rulebook.globs import depth, overlaps
from astronous.knowledge.rulebook.model import ACTIVE, Rule, Scope


@dataclass(frozen=True)
class Conflict:
    rule: Rule
    other: Rule

    def __str__(self) -> str:
        return (
            f"{self.rule.key} and {self.other.key} both rule on {_spoken(self.rule)} for the same work "
            f"({self.rule.scope}; {self.other.scope}); give one a narrower scope, or turn one off"
        )


def subject(rule: Rule) -> str:
    """Name what a rule is about. Two rules with one subject never reach the same agent for the same work."""
    if rule.topic:
        return f"topic {rule.topic.casefold()}"
    if rule.check and rule.check.kind == "max_size":
        return f"size in {rule.check.value[1]}"
    if rule.check and rule.check.kind in ("forbid", "require"):
        return f"pattern {rule.check.value[0]}"
    return f"text {' '.join(rule.text.casefold().split())}"


def breadth(scope: Scope) -> int:
    """Count the fields that narrow a scope."""
    return len(scope.named())


def find_conflicts(changed: Iterable[Rule], rules: Sequence[Rule]) -> list[Conflict]:
    """Return every active rule of `changed` that no precedence separates from another active rule."""
    rivals: dict[tuple[object, ...], list[Rule]] = defaultdict(list)
    for rule in rules:
        if rule.state == ACTIVE:
            rivals[_level(rule)].append(rule)
    return [
        Conflict(rule, other)
        for rule in changed
        if rule.state == ACTIVE
        for other in rivals[_level(rule)]
        if other.key != rule.key and _same_work(rule.scope, other.scope)
    ]


def _level(rule: Rule) -> tuple[object, ...]:
    return (subject(rule), rule.origin, breadth(rule.scope))


def _same_work(one: Scope, other: Scope) -> bool:
    for name in ("project", "role", "stage", "provider"):
        mine, theirs = getattr(one, name), getattr(other, name)
        if mine and theirs and not set(mine) & set(theirs):
            return False
    return _same_files(one.path, other.path)


def _same_files(mine: Collection[str], theirs: Collection[str]) -> bool:
    if not mine and not theirs:
        return True
    return any(depth(a) == depth(b) and overlaps(a, b) for a in mine or ("**",) for b in theirs or ("**",))


def _spoken(rule: Rule) -> str:
    kind, _, rest = subject(rule).partition(" ")
    return "the same text" if kind == "text" else f"{kind} `{rest}`" if kind != "size" else f"size {rest}"
