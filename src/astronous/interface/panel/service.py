"""Starts and stops the panel: one thread follows the coordinator, one serves browsers."""

import threading
from pathlib import Path
from types import TracebackType

from astronous.common.clock import Clock, system_clock
from astronous.common.errors import ConfigError
from astronous.interface.panel.coordinator import Coordinator
from astronous.interface.panel.mirror import Mirror
from astronous.interface.panel.routes import Routes
from astronous.interface.panel.server import Door, Server
from astronous.interface.panel.sessions import Sessions
from astronous.interface.panel.settings import LOOPBACK, PanelSettings


def open_sessions(home: Path, settings: PanelSettings, clock: Clock = system_clock) -> Sessions:
    return Sessions(home / "panel" / "sessions.json", settings.session, clock)


def make_link(settings: PanelSettings, port: int, token: str) -> str:
    """Put the token after `#`: browsers never send that part, so it reaches no log and no other site."""
    host = settings.hosts[0] if settings.hosts else settings.host
    shown = f"[{host}]" if ":" in host else host
    return f"http://{shown}:{port}/#enter={token}"


class Panel:
    """A running panel. Use it in a `with` block."""

    def __init__(
        self, settings: PanelSettings, coordinator: Coordinator, home: Path, clock: Clock = system_clock
    ) -> None:
        """Raises:
        ConfigError: The address is in use or does not exist.
        """
        self.sessions = open_sessions(home, settings, clock)
        self.mirror = Mirror(coordinator, settings.final_stages, clock)
        self._settings = settings
        self._stop = threading.Event()
        routes = Routes(coordinator, self.mirror, self.sessions, settings)
        configured = frozenset(name.lower() for name in settings.hosts)
        door = Door(LOOPBACK | {settings.host}, configured, settings.session)
        try:
            self._server = Server((settings.host, settings.port), routes.handle, door)
        except OSError as error:
            raise ConfigError(
                f"the panel cannot listen on {settings.host}:{settings.port}: {error.strerror}; "
                "another panel may be running there (then use `link`), or change `listen` in panel.yaml"
            ) from error
        self._threads = [
            threading.Thread(target=self.mirror.follow, args=(self._stop,), name="panel-mirror", daemon=True),
            threading.Thread(
                target=self._server.serve_forever, args=(0.05,), name="panel-server", daemon=True
            ),
        ]

    @property
    def port(self) -> int:
        return int(self._server.server_address[1])

    def issue_link(self) -> str:
        return make_link(self._settings, self.port, self.sessions.issue_link())

    def __enter__(self) -> "Panel":
        for thread in self._threads:
            thread.start()
        return self

    def __exit__(
        self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None
    ) -> None:
        # The mirror only reads, so nobody waits for the long answer it may be hearing.
        self._stop.set()
        self._server.shutdown()
        self._server.server_close()
