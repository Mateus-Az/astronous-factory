"""Which providers can take work right now, and which account of a provider to use.

Facts come in as data (a mapping or a file); this module does not read quotas or call a provider.
A provider with no accounts listed is taken as usable, without an account name. Using several accounts
has to respect each provider's terms; the owner enables an account, and nothing here enables one.
"""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from astronous.common import files
from astronous.common.errors import ConfigError
from astronous.routing.model_policy.policy import Policy


@dataclass(frozen=True)
class Account:
    """`running` agents are not in `used` yet. `recent` lists (project, role, minutes ago) the account ran."""

    name: str
    available: bool = True
    used: float = 0.0
    running: int = 0
    recent: tuple[tuple[str, str, float], ...] = ()


@dataclass(frozen=True)
class Want:
    """What a task asks of an account: its project and role, and the account it already used."""

    project: str | None
    role: str
    previous: str | None


@dataclass(frozen=True)
class Pick:
    account: str | None
    note: str = ""


Availability = Mapping[str, Sequence[Account]]


def is_usable(provider: str, availability: Availability) -> bool:
    accounts = availability.get(provider) or ()
    return not accounts or any(account.available for account in accounts)


def pick_account(provider: str, availability: Availability, policy: Policy, want: Want) -> Pick:
    """Choose the account for a task: its own while it has quota, else the least loaded, warm ones first.

    Load is `used + running * expected_use_per_task`, so tasks opened between two readings spread out.
    Accounts within `affinity_tolerance_pct` of the best may be preferred when one ran the same project
    and role within `cache_ttl_minutes`. Ties go to the name, so the order of the input never matters.
    """
    listed = availability.get(provider) or ()
    free = [account for account in listed if account.available]
    if not free:
        return Pick(None)
    if want.previous in {account.name for account in free}:
        return Pick(want.previous, f"kept account {want.previous}: its cache stays valid")
    ranked = sorted(free, key=lambda account: (_projected(account, policy), account.name))
    limit = _projected(ranked[0], policy) + policy.affinity_tolerance_pct
    near = [account for account in ranked if _projected(account, policy) <= limit]
    warm = [account for account in near if _is_warm(account, policy, want)]
    if warm and warm[0] is not ranked[0]:
        return Pick(warm[0].name, f"account {warm[0].name} ran this project and role recently")
    own_account_lost = want.previous in {account.name for account in listed}
    return Pick(ranked[0].name, f"account {want.previous} cannot take the task" if own_account_lost else "")


def _projected(account: Account, policy: Policy) -> float:
    return account.used + account.running * policy.expected_use_per_task


def _is_warm(account: Account, policy: Policy, want: Want) -> bool:
    return want.project is not None and any(
        (project, role) == (want.project, want.role) and minutes <= policy.cache_ttl_minutes
        for project, role, minutes in account.recent
    )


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
    available, used, running = raw.get("available", True), raw.get("used", 0), raw.get("running", 0)
    if not isinstance(available, bool) or not _number(used) or isinstance(running, bool):
        raise ConfigError(
            f"{path}: account {raw['account']!r} needs `available` true or false and a numeric `used`"
        )
    if not isinstance(running, int) or running < 0:
        raise ConfigError(f"{path}: account {raw['account']!r} needs `running` as a whole number, 0 or more")
    recent = tuple(_recent(item, raw["account"], path) for item in _list(raw.get("recent"), path))
    return Account(raw["account"], available, float(used), running, recent)


def _number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


def _recent(item: Any, account: str, path: Path) -> tuple[str, str, float]:
    if not isinstance(item, Mapping) or not isinstance(item.get("project"), str):
        raise ConfigError(
            f"{path}: account {account!r} `recent` entries need `project`, `role` and `minutes`"
        )
    if not isinstance(item.get("role"), str) or not _number(item.get("minutes")):
        raise ConfigError(
            f"{path}: account {account!r} `recent` entries need `project`, `role` and `minutes`"
        )
    return item["project"], item["role"], float(item["minutes"])
