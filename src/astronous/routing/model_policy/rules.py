"""Turns the owner's rules into the constraints that apply to one request.

The owner's rules sit above measured history and above every default. Contradictions are refused
here instead of being resolved by order.
"""

from collections.abc import Mapping
from dataclasses import dataclass

from astronous.common.errors import ConfigError
from astronous.routing.model_policy.policy import Choice, Policy, RequiredRule


@dataclass(frozen=True)
class Limit:
    """Rules that say who may take the work after the named providers; an empty `fallback` is nobody."""

    rules: tuple[str, ...]
    fallback: tuple[str, ...]


@dataclass(frozen=True)
class Constraints:
    forced: Mapping[str, str]
    vetoed_terms: tuple[str, ...]
    blocks_fallback: bool
    rule_ids: tuple[str, ...]
    providers: tuple[str, ...] = ()
    limit: Limit | None = None

    def is_vetoed(self, model: str) -> bool:
        return any(term in model for term in self.vetoed_terms)

    def allows(self, choice: Choice) -> bool:
        fixed = all(getattr(choice, field) == value for field, value in self.forced.items())
        if self.providers and self.limit and choice.provider not in (*self.providers, *self.limit.fallback):
            return False
        return fixed and not self.is_vetoed(choice.model)


def resolve_constraints(policy: Policy, facts: Mapping[str, str], owner_requested: bool) -> Constraints:
    """Collect the forced fields and vetoes whose conditions match `facts`.

    Raises:
        ConfigError: Two rules force different values or provider lists, or a rule forces a vetoed model.
    """
    forced: dict[str, str] = {}
    rule_ids: list[str] = []
    blocks = False
    listing: list[RequiredRule] = []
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
        if rule.providers or rule.fallback is not None:
            listing.append(rule)
    providers, limit = _provider_limit(listing, forced, blocks)
    vetoed: list[str] = []
    for veto in policy.forbidden:
        if veto.matches(facts) and not (veto.unless_requested and owner_requested):
            vetoed.extend(veto.models)
            rule_ids.append(veto.id)
    constraints = Constraints(forced, tuple(vetoed), blocks, tuple(rule_ids), providers, limit)
    if "model" in forced and constraints.is_vetoed(forced["model"]):
        raise ConfigError(
            f"the model {forced['model']!r} is forced and forbidden at once; fix the rules {rule_ids}"
        )
    return constraints


def _provider_limit(
    listing: list[RequiredRule], forced: dict[str, str], blocks: bool
) -> tuple[tuple[str, ...], Limit | None]:
    """Merge the provider lists of `listing`; a single forced provider beside `fallback` becomes a list."""
    if not listing:
        return (), None
    lists = {rule.providers for rule in listing if rule.providers}
    fallbacks = {rule.fallback for rule in listing if rule.fallback}
    if "provider" in forced and any(rule.fallback is not None for rule in listing):
        lists.add((forced.pop("provider"),))
    ids = tuple(rule.id for rule in listing)
    if len(lists) > 1 or len(fallbacks) > 1 or (lists and "provider" in forced):
        raise ConfigError(f"rules {', '.join(ids)} name different providers; make them agree")
    providers = next(iter(lists), ())
    if blocks:
        return providers, Limit(ids, ())
    return providers, Limit(ids, next(iter(fallbacks))) if fallbacks else None
