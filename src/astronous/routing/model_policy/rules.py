"""Turns the owner's rules into the constraints that apply to one request.

The owner's rules sit above measured history and above every default. Contradictions are refused
here instead of being resolved by order.
"""

from collections.abc import Mapping
from dataclasses import dataclass

from astronous.common.errors import ConfigError
from astronous.routing.model_policy.policy import Choice, Policy


@dataclass(frozen=True)
class Constraints:
    forced: Mapping[str, str]
    vetoed_terms: tuple[str, ...]
    blocks_fallback: bool
    rule_ids: tuple[str, ...]

    def is_vetoed(self, model: str) -> bool:
        return any(term in model for term in self.vetoed_terms)

    def allows(self, choice: Choice) -> bool:
        fixed = all(getattr(choice, field) == value for field, value in self.forced.items())
        return fixed and not self.is_vetoed(choice.model)


def resolve_constraints(policy: Policy, facts: Mapping[str, str], owner_requested: bool) -> Constraints:
    """Collect the forced fields and vetoes whose conditions match `facts`.

    Raises:
        ConfigError: Two rules force different values of one field, or a rule forces a vetoed model.
    """
    forced: dict[str, str] = {}
    rule_ids: list[str] = []
    blocks = False
    for rule in policy.required:
        if not rule.matches(facts):
            continue
        for field, value in rule.force.items():
            if forced.setdefault(field, value) != value:
                raise ConfigError(
                    f"rule {rule.id} forces {field} {value!r} but another rule forces {forced[field]!r}"
                )
        blocks = blocks or rule.blocks_fallback
        rule_ids.append(rule.id)
    vetoed: list[str] = []
    for veto in policy.forbidden:
        if veto.matches(facts) and not (veto.unless_requested and owner_requested):
            vetoed.extend(veto.models)
            rule_ids.append(veto.id)
    constraints = Constraints(forced, tuple(vetoed), blocks, tuple(rule_ids))
    if "model" in forced and constraints.is_vetoed(forced["model"]):
        raise ConfigError(
            f"the model {forced['model']!r} is forced and forbidden at once; fix the rules {rule_ids}"
        )
    return constraints
