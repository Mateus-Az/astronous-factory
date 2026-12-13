"""The policy file: owner rules, safe defaults and thresholds, parsed and validated.

Parsing only. Choosing lives in `chooser`; nothing here reads history or accounts. An unknown name is
refused here, so a typo can never turn into silent default behavior later.
"""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from astronous.common import files
from astronous.common.errors import ConfigError

CRITERIA = ("kind", "role", "risk")
FORCEABLE = ("provider", "model", "effort")
ANY_ROLE = "*"
BUNDLED_POLICY = Path(__file__).with_name("default_policy.yaml")


@dataclass(frozen=True)
class Choice:
    provider: str
    model: str
    effort: str


@dataclass(frozen=True)
class RequiredRule:
    """The owner fixes some fields of the choice; `blocks_fallback` forbids switching provider.

    `providers` are tried in order. `fallback` names who may take over after them: empty is nobody,
    None means the rule does not say.
    """

    id: str
    when: Mapping[str, frozenset[str]]
    force: Mapping[str, str]
    blocks_fallback: bool
    providers: tuple[str, ...] = ()
    fallback: tuple[str, ...] | None = None

    def matches(self, facts: Mapping[str, str]) -> bool:
        return _matches(self.when, facts)


@dataclass(frozen=True)
class ForbiddenRule:
    """The owner vetoes every model whose name contains one of `models`."""

    id: str
    when: Mapping[str, frozenset[str]]
    models: tuple[str, ...]
    unless_requested: bool

    def matches(self, facts: Mapping[str, str]) -> bool:
        return _matches(self.when, facts)


@dataclass(frozen=True)
class DiffReview:
    """Thresholds that move the reviewer to the largest or smallest model once the diff is known."""

    role: str
    large_lines: int
    small_lines: int
    small_files: int


@dataclass(frozen=True)
class Policy:
    risk_levels: tuple[str, ...]
    default_risk: str
    efforts: tuple[str, ...]
    effort_ladder: tuple[str, ...]
    model_ladder: tuple[str, ...]
    required: tuple[RequiredRule, ...]
    forbidden: tuple[ForbiddenRule, ...]
    provider_priority: tuple[str, ...]
    defaults: Mapping[str, Mapping[str, Choice]]
    min_samples: int
    quality_floor: float
    strict_quality_floor: float
    exploration_every: int
    diff_review: DiffReview | None
    expected_use_per_task: float = 2.0
    affinity_tolerance_pct: float = 5.0
    cache_ttl_minutes: float = 60.0
    escalate_after: int = 1
    """Failed attempts that buy one step on the ladders."""
    cell_providers: Mapping[tuple[str, str], tuple[str, ...]] = field(default_factory=dict)
    """(role, risk) to the providers of a cell that lists several; its Choice holds the first."""

    @property
    def strict_risk(self) -> str:
        return self.risk_levels[-1]

    def provider_rank(self, provider: str) -> int:
        if provider in self.provider_priority:
            return self.provider_priority.index(provider)
        return len(self.provider_priority)


def _matches(when: Mapping[str, frozenset[str]], facts: Mapping[str, str]) -> bool:
    return all(facts[criterion] in allowed for criterion, allowed in when.items())


def load_policy(path: Path) -> Policy:
    """Read and validate a policy file.

    Raises:
        ConfigError: The file is missing, is not YAML, or breaks a rule listed in the module page.
    """
    data = files.read_yaml(path)
    if data is None:
        raise ConfigError(f"{path} does not exist or is empty; copy the bundled default_policy.yaml there")
    try:
        return parse_policy(data)
    except ConfigError as error:
        raise ConfigError(f"{path}: {error}") from error


def parse_policy(data: object) -> Policy:
    """Validate a policy already loaded from YAML."""
    root = _mapping(data, "policy")
    risks = _names(root.get("risk_levels"), "risk_levels")
    efforts = _names(root.get("efforts"), "efforts")
    ladders = _mapping(root.get("ladders"), "ladders")
    quality_floor = _fraction(root.get("quality_floor"), "quality_floor")
    strict_floor = _fraction(root.get("strict_quality_floor"), "strict_quality_floor")
    if strict_floor < quality_floor:
        raise ConfigError("strict_quality_floor must not be lower than quality_floor")
    return Policy(
        risk_levels=risks,
        default_risk=_one_of(root.get("default_risk"), risks, "default_risk"),
        efforts=efforts,
        effort_ladder=_each_in(_names(ladders.get("effort"), "ladders.effort"), efforts, "ladders.effort"),
        model_ladder=_names(ladders.get("model"), "ladders.model"),
        required=tuple(
            _parse_required(raw, i, risks, efforts) for i, raw in enumerate(_items(root, "required"))
        ),
        forbidden=tuple(_parse_forbidden(raw, i, risks) for i, raw in enumerate(_items(root, "forbidden"))),
        provider_priority=_names(root.get("provider_priority"), "provider_priority"),
        defaults=_parse_defaults(root.get("defaults"), risks, efforts),
        cell_providers=_parse_cell_providers(root.get("defaults")),
        min_samples=_count(root.get("min_samples"), "min_samples", minimum=1),
        quality_floor=quality_floor,
        strict_quality_floor=strict_floor,
        exploration_every=_count(root.get("exploration_every"), "exploration_every", minimum=0),
        diff_review=_parse_diff_review(root.get("diff_review")),
        expected_use_per_task=_amount(root, "expected_use_per_task", Policy.expected_use_per_task),
        affinity_tolerance_pct=_amount(root, "affinity_tolerance_pct", Policy.affinity_tolerance_pct),
        cache_ttl_minutes=_amount(root, "cache_ttl_minutes", Policy.cache_ttl_minutes),
        escalate_after=_count(root.get("escalate_after", 1), "escalate_after", minimum=1),
    )


def _parse_required(raw: object, index: int, risks: Sequence[str], efforts: Sequence[str]) -> RequiredRule:
    where = f"required[{index}]"
    rule = _mapping(raw, where)
    force = _mapping(rule.get("force"), f"{where}.force")
    unknown = set(force) - {*FORCEABLE, "providers"}
    if not force or unknown:
        raise ConfigError(
            f"{where}.force must set some of {', '.join(FORCEABLE)}; got {sorted(unknown) or 'nothing'}"
        )
    if "effort" in force:
        _one_of(force["effort"], efforts, f"{where}.force.effort")
    providers = _parse_providers(force, f"{where}.force") if "providers" in force else ()
    fallback = _parse_fallback(rule, where)
    default_blocks = "provider" in force or "model" in force or bool(providers)
    blocks = rule.get("blocks_fallback", default_blocks) if fallback is None else not fallback
    return RequiredRule(
        id=_rule_id(rule, where),
        when=_parse_when(rule.get("when"), where, risks),
        force={key: str(value) for key, value in force.items() if key != "providers"},
        blocks_fallback=_flag(blocks, f"{where}.blocks_fallback"),
        providers=providers,
        fallback=fallback,
    )


def _parse_providers(raw: Mapping[str, Any], where: str) -> tuple[str, ...]:
    if "provider" in raw:
        raise ConfigError(f"{where} has both provider and providers; keep one")
    return tuple(dict.fromkeys(_names(raw["providers"], f"{where}.providers")))


def _parse_fallback(rule: Mapping[str, Any], where: str) -> tuple[str, ...] | None:
    if "fallback" not in rule:
        return None
    if "blocks_fallback" in rule:
        raise ConfigError(f"{where} has both fallback and blocks_fallback; keep one")
    if rule["fallback"] == "none":
        return ()
    return tuple(dict.fromkeys(_names(rule["fallback"], f"{where}.fallback")))


def _parse_forbidden(raw: object, index: int, risks: Sequence[str]) -> ForbiddenRule:
    where = f"forbidden[{index}]"
    rule = _mapping(raw, where)
    return ForbiddenRule(
        id=_rule_id(rule, where),
        when=_parse_when(rule.get("when"), where, risks),
        models=_names(rule.get("models"), f"{where}.models"),
        unless_requested=_flag(rule.get("unless_requested", False), f"{where}.unless_requested"),
    )


def _parse_when(raw: object, where: str, risks: Sequence[str]) -> Mapping[str, frozenset[str]]:
    if raw is None:
        return {}
    conditions = _mapping(raw, f"{where}.when")
    unknown = set(conditions) - set(CRITERIA)
    if unknown:
        raise ConfigError(f"{where}.when has unknown keys {sorted(unknown)}; use {', '.join(CRITERIA)}")
    parsed = {key: frozenset(_names(value, f"{where}.when.{key}")) for key, value in conditions.items()}
    for risk in parsed.get("risk", ()):
        _one_of(risk, risks, f"{where}.when.risk")
    return parsed


def _parse_defaults(
    raw: object, risks: Sequence[str], efforts: Sequence[str]
) -> Mapping[str, Mapping[str, Choice]]:
    roles = _mapping(raw, "defaults")
    if ANY_ROLE not in roles:
        raise ConfigError(f'defaults needs a "{ANY_ROLE}" entry for roles it does not list')
    matrix: dict[str, Mapping[str, Choice]] = {}
    for role, cells in roles.items():
        cells = _mapping(cells, f"defaults.{role}")
        if set(cells) != set(risks):
            raise ConfigError(f"defaults.{role} must have exactly the risk levels {', '.join(risks)}")
        matrix[str(role)] = {
            risk: _parse_choice(cells[risk], f"defaults.{role}.{risk}", efforts) for risk in risks
        }
    return matrix


def _parse_cell_providers(raw: object) -> Mapping[tuple[str, str], tuple[str, ...]]:
    """Read the lists of cells that `_parse_defaults` has already validated."""
    return {
        (str(role), str(risk)): _parse_providers(cell, f"defaults.{role}.{risk}")
        for role, cells in _mapping(raw, "defaults").items()
        for risk, cell in cells.items()
        if "providers" in cell
    }


def _parse_choice(raw: object, where: str, efforts: Sequence[str]) -> Choice:
    cell = _mapping(raw, where)
    providers = _parse_providers(cell, where) if "providers" in cell else ()
    return Choice(
        provider=providers[0] if providers else _text(cell.get("provider"), f"{where}.provider"),
        model=_text(cell.get("model"), f"{where}.model"),
        effort=_one_of(cell.get("effort"), efforts, f"{where}.effort"),
    )


def _parse_diff_review(raw: object) -> DiffReview | None:
    if raw is None:
        return None
    review = _mapping(raw, "diff_review")
    parsed = DiffReview(
        role=_text(review.get("role"), "diff_review.role"),
        large_lines=_count(review.get("large_lines"), "diff_review.large_lines", minimum=1),
        small_lines=_count(review.get("small_lines"), "diff_review.small_lines", minimum=0),
        small_files=_count(review.get("small_files"), "diff_review.small_files", minimum=0),
    )
    if parsed.small_lines >= parsed.large_lines:
        raise ConfigError("diff_review.small_lines must be lower than diff_review.large_lines")
    return parsed


def _items(root: Mapping[str, Any], key: str) -> Sequence[object]:
    value = root.get(key)
    if value is None:
        return ()
    if not isinstance(value, list):
        raise ConfigError(f"{key} must be a list of rules")
    return value


def _rule_id(rule: Mapping[str, Any], where: str) -> str:
    return _text(rule.get("id"), f"{where}.id")


def _mapping(value: object, where: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ConfigError(f"{where} must be a mapping; check the policy file")
    return value


def _text(value: object, where: str) -> str:
    if not isinstance(value, str) or not value:
        raise ConfigError(f"{where} must be a non-empty text")
    return value


def _names(value: object, where: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not value or not all(isinstance(item, str) and item for item in value):
        raise ConfigError(f"{where} must be a non-empty list of names")
    return tuple(value)


def _one_of(value: object, allowed: Sequence[str], where: str) -> str:
    if not isinstance(value, str) or value not in allowed:
        raise ConfigError(f"{where}: unknown value {value!r}; use one of {', '.join(allowed)}")
    return value


def _each_in(values: Sequence[str], allowed: Sequence[str], where: str) -> tuple[str, ...]:
    return tuple(_one_of(value, allowed, where) for value in values)


def _count(value: object, where: str, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ConfigError(f"{where} must be a whole number of at least {minimum}")
    return value


def _amount(root: Mapping[str, Any], key: str, default: float) -> float:
    value = root.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value) or value < 0:
        raise ConfigError(f"{key} must be a finite number of at least 0")
    return float(value)


def _fraction(value: object, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or not 0 < value <= 1:
        raise ConfigError(f"{where} must be a number above 0 and at most 1")
    return float(value)


def _flag(value: object, where: str) -> bool:
    if not isinstance(value, bool):
        raise ConfigError(f"{where} must be true or false")
    return value
