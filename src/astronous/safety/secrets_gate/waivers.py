"""Waivers: a recorded, expiring permission for one known value in one place.

A waiver is keyed by the fingerprint of the value, so a different secret in the same file is still blocked.
"""

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

import yaml

from astronous.common.errors import ConfigError
from astronous.common.files import exclusive_lock, read_yaml, write_text
from astronous.safety.secrets_gate.model import Finding, Waived

ANY_RULE = "*"
FINGERPRINT = re.compile(r"[0-9a-f]{12}")
REQUIRED_FIELDS = ("path", "fingerprint", "reason", "owner", "expires")


@dataclass(frozen=True)
class Waiver:
    id: str
    path: str
    rule: str
    fingerprint: str
    reason: str
    owner: str
    created: date
    expires: date

    def covers(self, finding: Finding) -> bool:
        """True when path, rule and fingerprint all match; the expiry is judged separately."""
        return (
            self.fingerprint == finding.fingerprint
            and self.rule in (ANY_RULE, finding.rule)
            and (finding.path == self.path or fnmatchcase(finding.path, self.path))
        )

    def is_active(self, today: date) -> bool:
        """A waiver dated in the future has not started: its validity would be longer than allowed."""
        return self.created <= today <= self.expires

    def to_dict(self) -> dict[str, str]:
        return {
            "id": self.id,
            "path": self.path,
            "rule": self.rule,
            "fingerprint": self.fingerprint,
            "reason": self.reason,
            "owner": self.owner,
            "created": self.created.isoformat(),
            "expires": self.expires.isoformat(),
        }


def parse_waiver(raw: Mapping[str, Any], today: date, max_days: int) -> Waiver:
    """Validate one waiver.

    Raises:
        ConfigError: A field is missing or malformed, the path covers every file, or the validity is too long.
    """
    if not isinstance(raw, Mapping):
        raise ConfigError(f"a waiver must be a mapping with {list(REQUIRED_FIELDS)}, got {raw!r}")
    missing = [name for name in REQUIRED_FIELDS if not str(raw.get(name) or "").strip()]
    if missing:
        raise ConfigError(f"waiver is missing {missing}; every waiver needs {list(REQUIRED_FIELDS)}")
    path, fingerprint = str(raw["path"]).strip(), str(raw["fingerprint"])
    if not path.strip("*?/."):
        raise ConfigError(f'waiver path "{path}" would cover every file; name the file or a narrower glob')
    if not FINGERPRINT.fullmatch(fingerprint):
        raise ConfigError("waiver fingerprint must be 12 lowercase hex characters, as the finding shows it")
    created, expires = _date(raw.get("created") or today, "created"), _date(raw["expires"], "expires")
    if expires > created + timedelta(days=max_days):
        raise ConfigError(
            f"waiver is valid for more than {max_days} days; shorten `expires` and renew it later"
        )
    return Waiver(
        id=str(raw.get("id") or f"waiver-{fingerprint[:8]}"),
        path=path,
        rule=str(raw.get("rule") or ANY_RULE),
        fingerprint=fingerprint,
        reason=str(raw["reason"]).strip(),
        owner=str(raw["owner"]).strip(),
        created=created,
        expires=expires,
    )


def load_waivers(path: Path, today: date, max_days: int) -> list[Waiver]:
    """Return the waivers of a file; no file means none.

    Raises:
        ConfigError: The file is not a valid waiver list. A broken list never turns into "no waivers".
    """
    data = read_yaml(path, {})
    entries = data.get("waivers") if isinstance(data, dict) else None
    if entries is None and data:
        raise ConfigError(f"{path} must be a mapping with a `waivers` list")
    if not isinstance(entries or [], list):
        raise ConfigError(f"`waivers` in {path} must be a list")
    return [parse_waiver(entry, today, max_days) for entry in entries or []]


def add_waiver(path: Path, raw: Mapping[str, Any], today: date, max_days: int) -> Waiver:
    """Validate a new waiver and store it atomically; the same path, rule and fingerprint is replaced.

    Raises:
        ConfigError: The waiver is invalid, has already expired, or starts in the future.
    """
    waiver = parse_waiver({"created": today, **raw}, today, max_days)
    if waiver.expires < today:
        raise ConfigError("waiver expiry is already in the past; choose a date from today on")
    if waiver.created > today:
        raise ConfigError("waiver `created` is in the future; a waiver starts today, so omit `created`")
    same = (waiver.path, waiver.rule, waiver.fingerprint)
    with exclusive_lock(path.with_name(f"{path.name}.lock")):
        kept = [
            item
            for item in load_waivers(path, today, max_days)
            if (item.path, item.rule, item.fingerprint) != same
        ]
        document = {"waivers": [item.to_dict() for item in [*kept, waiver]]}
        write_text(path, yaml.safe_dump(document, sort_keys=False))
    return waiver


def apply_waivers(
    findings: Iterable[Finding], waivers: Sequence[Waiver], today: date
) -> tuple[list[Finding], list[Waived]]:
    """Split findings into those still blocking and those an active waiver covers.

    A finding that only an expired waiver covers stays blocking and says so in `waiver_expired`.
    """
    blocking, waived = [], []
    for finding in findings:
        covering = [waiver for waiver in waivers if waiver.covers(finding)]
        active = [waiver for waiver in covering if waiver.is_active(today)]
        if active:
            waived.append(Waived(finding.path, finding.line, finding.rule, active[0].id))
        else:
            blocking.append(replace(finding, waiver_expired=bool(covering)))
    return blocking, waived


def _date(value: Any, name: str) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except ValueError as error:
        raise ConfigError(f"waiver `{name}` must be a date such as 2030-01-31, got {value!r}") from error
