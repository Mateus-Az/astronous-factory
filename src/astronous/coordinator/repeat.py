"""Work beside the decisions that comes back after a pause and must never end the coordinator."""

import logging
import sqlite3
import threading
from collections.abc import Callable

from astronous.common.errors import AstronousError

_log = logging.getLogger(__name__)


def repeat(work: Callable[[], None], every_s: float, stop: threading.Event, failure: str) -> None:
    while not stop.is_set():
        try:
            work()
        except (AstronousError, OSError, sqlite3.Error) as error:
            _log.error("%s: %s", failure, error)
        stop.wait(every_s)
