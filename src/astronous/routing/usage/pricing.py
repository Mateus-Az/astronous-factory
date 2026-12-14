"""Optional price of a call, from a table the user provides.

It never invents a price: tokens without a tariff are counted apart, and the cost is then a lower bound.
"""

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from astronous.common.errors import ConfigError
from astronous.routing.usage.model import Tokens

_RATE_FIELDS = ("input", "output", "cache_write", "cache_read")
_DATE_SUFFIX = re.compile(r"-?\d{8}$")
_PER_TOKENS = Decimal(1_000_000)


@dataclass(frozen=True)
class Cost:
    usd: Decimal
    """Exact, not rounded: sums stay independent of the order of the calls."""
    unpriced_tokens: int
    long_context: bool


def normalize_model(name: str) -> str:
    """Make `Model.A-20250101` and `model-a` compare equal."""
    return _DATE_SUFFIX.sub("", name.lower().replace(".", "-"))


class PriceTable:
    """Rates in USD per million tokens, found by the longest model-name prefix."""

    def __init__(self, table: Mapping[str, Mapping[str, Any]]) -> None:
        self._tariffs = {normalize_model(model): self._parse(model, entry) for model, entry in table.items()}

    def cost(self, model: str, tokens: Tokens) -> Cost:
        """Price one call. A prompt above the model's `long_context.above_tokens` uses the long-context rates."""
        tariff, long_rates = self._find(model)
        use_long = long_rates is not None and tokens.prompt > long_rates["above_tokens"]
        rates = {**tariff, **long_rates} if use_long and long_rates else tariff
        usd, unpriced = Decimal(0), 0
        for name in _RATE_FIELDS:
            count = getattr(tokens, name)
            if rates.get(name) is None:
                unpriced += count
            else:
                usd += Decimal(count) * rates[name] / _PER_TOKENS
        return Cost(usd, unpriced, use_long)

    def _find(self, model: str) -> tuple[dict[str, Any], dict[str, Any] | None]:
        wanted = normalize_model(model)
        matches = [name for name in self._tariffs if wanted.startswith(name)]
        if not matches:
            return {}, None
        return self._tariffs[max(matches, key=len)]

    @staticmethod
    def _parse(model: str, entry: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None]:
        rates = {name: _rate(model, name, entry.get(name)) for name in _RATE_FIELDS}
        raw_long = entry.get("long_context")
        if raw_long is None:
            return rates, None
        if not isinstance(raw_long.get("above_tokens"), int):
            raise ConfigError(f"prices.{model}.long_context needs an integer above_tokens")
        long_rates = {name: _rate(model, name, raw_long[name]) for name in _RATE_FIELDS if name in raw_long}
        return rates, {**long_rates, "above_tokens": raw_long["above_tokens"]}


def _rate(model: str, name: str, value: Any) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value) or value < 0:
        raise ConfigError(f"prices.{model}.{name} must be a number of zero or more, or null, got {value!r}")
    return Decimal(str(value))
