"""Builds the environment of a command from an allow list. Nothing else of the caller's passes."""

import re
from collections.abc import Iterable, Mapping
from fnmatch import fnmatchcase

from astronous.safety.sandbox.system import variable_name

SECRET_NAME = re.compile(r"TOKEN|SECRET|PASSW|CREDENTIAL|AUTH|KEY|COOKIE|SESSION", re.IGNORECASE)


def allowed_environment(
    caller: Mapping[str, str], allowed: Iterable[str], granted: Mapping[str, str]
) -> dict[str, str]:
    """Return the allowed variables of the caller with the ones granted to the task on top."""
    patterns = tuple(map(variable_name, allowed))
    kept = {name: value for name, value in caller.items() if _is_allowed(variable_name(name), patterns)}
    return dict(sorted({**kept, **granted}.items()))


def _is_allowed(name: str, patterns: tuple[str, ...]) -> bool:
    if name in patterns:
        return True
    return not SECRET_NAME.search(name) and any(fnmatchcase(name, pattern) for pattern in patterns)
