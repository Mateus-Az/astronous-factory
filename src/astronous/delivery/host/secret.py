"""Reads a secret from the place the configuration names, and keeps it out of every text."""

import re
from collections.abc import Mapping

from astronous.common.access import remedy_if_exposed
from astronous.common.errors import ConfigError
from astronous.common.files import decode_written
from astronous.delivery.host.settings import SecretSource


class Secret:
    """A value that does not show itself in a message, a log line or a traceback."""

    def __init__(self, value: str) -> None:
        self._value = value

    def reveal(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return "Secret(hidden)"


def read_secret(source: SecretSource, environ: Mapping[str, str]) -> Secret:
    """Return the secret.

    Raises:
        ConfigError: It is missing, other users can read the file, or it has spaces or control characters.
    """
    if source.file is None:
        place, value = f"the variable {source.environment}", environ.get(source.environment, "")
    else:
        place = str(source.file)
        try:
            if remedy := remedy_if_exposed(source.file):
                raise ConfigError(f"{place} can be read by other users; run: {remedy}")
            value = decode_written(source.file.read_bytes())
        except (OSError, UnicodeDecodeError) as error:
            raise ConfigError(f"cannot read the secret in {place}: {type(error).__name__}") from error
    if not re.fullmatch(r"[!-~]+", value.strip()):
        raise ConfigError(f"{place} must hold one secret, without spaces")
    return Secret(value.strip())
