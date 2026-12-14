"""Repeats the cycle of one project until it is told to stop. The webhook only makes the next cycle come sooner."""

import threading
import time
from collections.abc import Callable, Mapping
from contextlib import nullcontext

from astronous.delivery.host.connector import Connector, Report
from astronous.delivery.host.secret import read_secret
from astronous.delivery.host.settings import Settings
from astronous.delivery.host.webhook import Doorbell

SHORTEST_PAUSE = 5.0
"""Between two cycles, however often the doorbell rings."""


def watch(
    connector: Connector,
    settings: Settings,
    environ: Mapping[str, str],
    stop: threading.Event,
    bell: threading.Event,
    show: Callable[[Report], None],
) -> None:
    """Run cycles until `stop` is set. Ring `bell` after setting it, to end a pause.

    Raises:
        ConfigError: The secret of the webhook cannot be read.
    """
    hook = settings.webhook
    with Doorbell(hook, read_secret(hook.secret, environ), bell.set) if hook else nullcontext():
        while not stop.is_set():
            report = connector.cycle()
            show(report)
            bell.wait(max(0.0, report.retry_at - time.time(), 0.0 if report.more else settings.poll))
            bell.clear()
            stop.wait(min(SHORTEST_PAUSE, settings.poll))
