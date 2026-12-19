"""The factory's side kept in files, so this module works alone: events arrive as files, deliveries are read from files."""

import json
from collections.abc import Iterator
from dataclasses import asdict
from pathlib import Path
from typing import Any

from astronous.common.errors import StateError
from astronous.common.files import read_json, write_json
from astronous.common.names import file_name
from astronous.delivery.host.inbound import digest
from astronous.delivery.host.model import Delivery, Event, delivery_from


class FolderFactory:
    def __init__(self, root: Path) -> None:
        self._events = root / "events"
        self._deliveries = root / "deliveries"

    def accept(self, event: Event) -> bool:
        path = self._events / f"{digest(event.key)}.json"
        if path.exists():
            return False
        write_json(path, {**asdict(event), "untrusted": ["title", "text", "author"]})
        return True

    def deliveries(self) -> Iterator[Delivery]:
        for path in sorted(self._deliveries.glob("*.json")):
            raw = read_json(path)
            if not isinstance(raw, dict):
                raise StateError(f"{path} is not a delivery; remove it and deliver again")
            yield delivery_from(raw)

    def deliver(self, delivery: Delivery) -> None:
        """Replace what the host should show about one request."""
        content = json.loads(json.dumps(asdict(delivery)))
        write_json(self._deliveries / f"{file_name(delivery.request)}.json", content)

    def events(self) -> list[dict[str, Any]]:
        """Return every event, oldest first."""
        found = [read_json(path) for path in self._events.glob("*.json")]
        return sorted(found, key=lambda event: (event["at"], event["key"]))
