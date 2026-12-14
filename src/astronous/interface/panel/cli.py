"""The command of the panel: `serve` runs it, `link` prints a new login link for the one that runs."""

import argparse
import getpass
import os
import signal
import sys
import threading
from collections.abc import Mapping, Sequence
from pathlib import Path

from astronous.common.errors import AstronousError, ConfigError
from astronous.common.paths import config_path, home
from astronous.config import FILE_NAME, load_factory
from astronous.config.sections import ANY_ADDRESS
from astronous.interface.panel.coordinator import HttpCoordinator
from astronous.interface.panel.service import Panel, make_link, open_sessions
from astronous.interface.panel.settings import PanelSettings, read_settings


def main(argv: Sequence[str] | None = None, environ: Mapping[str, str] = os.environ) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m astronous.interface.panel",
        description="A local web page for the people of the factory.",
    )
    parser.add_argument("command", nargs="?", choices=("serve", "link"), default="serve")
    options = parser.parse_args(argv)
    try:
        settings = read_settings(config_path("panel", environ), getpass.getuser())
        if options.command == "link":
            print_link(settings, home(environ))
        else:
            serve(settings, home(environ))
    except AstronousError as error:
        print(f"panel: {error}", file=sys.stderr)
        return 2
    return 0


def print_link(settings: PanelSettings, folder: Path) -> None:
    print(make_link(settings, settings.port, open_sessions(folder, settings).issue_link()))


def serve(settings: PanelSettings, folder: Path) -> None:
    stop = threading.Event()
    with Panel(settings, connect(folder), folder) as panel:
        for number in (signal.SIGINT, signal.SIGTERM):
            signal.signal(number, lambda *_: stop.set())
        print(f"Open this link within five minutes; it works once:\n{panel.issue_link()}", flush=True)
        stop.wait()


def connect(folder: Path) -> HttpCoordinator:
    """Read the address and the operator's secret from the factory's configuration."""
    factory = load_factory(folder / FILE_NAME)
    try:
        secret = factory.operator_secret.read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError) as error:
        raise ConfigError(f"the secret in {factory.operator_secret} cannot be read: {error}") from error
    if not secret or not secret.isprintable():
        raise ConfigError(f"{factory.operator_secret} must hold one line of text")
    host = "127.0.0.1" if factory.host == ANY_ADDRESS else factory.host
    return HttpCoordinator(host, factory.port, secret)
