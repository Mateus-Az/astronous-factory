"""Creates the first `astronous.yaml` and its two secrets. Never replaces a file that exists."""

import os
import secrets
from collections.abc import Callable
from pathlib import Path

from astronous.common.access import make_private
from astronous.common.errors import ConfigError
from astronous.config import FILE_NAME

TEMPLATE = Path(__file__).with_name("template.yaml")
SECRET_NAMES = ("worker", "operator")


def _new_secret() -> str:
    return secrets.token_urlsafe(32)


def create_home(home: Path, new_secret: Callable[[], str] = _new_secret) -> tuple[Path, ...]:
    """Write what is missing and return it. Running it again repairs a home without touching the rest.

    Raises:
        ConfigError: The directory cannot be written.
    """
    wanted = {home / "secrets" / name: new_secret() + "\n" for name in SECRET_NAMES}
    wanted[home / FILE_NAME] = TEMPLATE.read_text(encoding="utf-8")
    try:
        (home / "secrets").mkdir(parents=True, exist_ok=True, mode=0o700)
        return tuple(path for path, text in wanted.items() if _create(path, text))
    except OSError as error:
        raise ConfigError(f"{home} cannot be prepared: {error}") from error


def _create(path: Path, text: str) -> bool:
    try:
        # The mode comes with the file: changing it later would leave the secret readable for a moment.
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return False
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        if path.name in SECRET_NAMES:
            make_private(path)  # Windows ignores the mode, so the list is set while the file is still empty.
        stream.write(text)
    return True
