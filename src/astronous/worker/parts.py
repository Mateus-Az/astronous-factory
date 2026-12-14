"""What one machine is made of, so that the loop receives its parts ready and tests may replace them."""

from dataclasses import dataclass
from importlib import metadata

from astronous.worker.context import Tools
from astronous.worker.facts import FactBoard
from astronous.worker.mailbox import Mailbox
from astronous.worker.sensors import Sensors
from astronous.worker.spool import Spool


@dataclass(frozen=True)
class Parts:
    tools: Tools
    spool: Spool
    sensors: Sensors
    board: FactBoard
    mailbox: Mailbox


def installed_version() -> str:
    try:
        return metadata.version("astronous-factory")
    except metadata.PackageNotFoundError:
        return "not installed"
