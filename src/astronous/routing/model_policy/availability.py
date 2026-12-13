"""Which providers can take work right now, and which account of a provider to use.

Facts come in as data (a mapping or a file); this module does not read quotas or call a provider.
A provider with no accounts listed is taken as usable, without an account name.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from astronous.common import files
from astronous.common.errors import ConfigError


@dataclass(frozen=True)
class Account:
    name: str
    available: bool = True
    used: float = 0.0


Availability = Mapping[str, Sequence[Account]]


def is_usable(provider: str, availability: Availability) -> bool:
    accounts = availability.get(provider) or ()
    return not accounts or any(account.available for account in accounts)


def best_account(provider: str, availability: Availability) -> str | None:
    """Return the available account with the lowest use; the name breaks ties."""
    free = [account for account in availability.get(provider) or () if account.available]
    if not free:
        return None
    return min(free, key=lambda account: (account.used, account.name)).name


def load_availability(path: Path) -> Availability:
    """Read `{provider: [{account: name, available: true, used: 12.5}]}` from YAML or JSON.

    Raises:
        ConfigError: The file is missing or a provider entry is malformed.
    """
    data = files.read_yaml(path)
    if not isinstance(data, Mapping):
        raise ConfigError(f"{path} must map each provider to a list of accounts")
    return {
        str(provider): tuple(_account(raw, path) for raw in _list(accounts, path))
        for provider, accounts in data.items()
    }


def _list(value: Any, path: Path) -> Sequence[Any]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise ConfigError(f"{path}: a provider must list its accounts")
    return value


def _account(raw: Any, path: Path) -> Account:
    if not isinstance(raw, Mapping) or not isinstance(raw.get("account"), str):
        raise ConfigError(f"{path}: each account needs an `account` name")
    available, used = raw.get("available", True), raw.get("used", 0)
    if not isinstance(available, bool) or isinstance(used, bool) or not isinstance(used, int | float):
        raise ConfigError(
            f"{path}: account {raw['account']!r} needs `available` true or false and a numeric `used`"
        )
    return Account(name=raw["account"], available=available, used=float(used))
