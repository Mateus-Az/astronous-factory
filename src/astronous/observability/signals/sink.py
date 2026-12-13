"""Where requests go. The coordinator reads the outbox, or an owner wires a sink that calls its API."""

from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

from astronous.common.errors import StateError
from astronous.common.files import write_json
from astronous.observability.signals.model import Operation


class RequestSink(Protocol):
    def send(self, operation: Operation) -> None:
        """Deliver the operation. It must be safe to call twice with the same `operation.id`."""


class OutboxSink:
    """One file per operation, named by its id: sending twice rewrites the same file."""

    def __init__(self, directory: Path, max_files: int) -> None:
        self._directory = directory
        self._max_files = max_files

    def pending(self) -> int:
        if not self._directory.is_dir():
            return 0
        return sum(1 for entry in self._directory.iterdir() if entry.suffix == ".json")

    def check_room(self, operations: Sequence[Operation]) -> None:
        pending = self.pending()
        wanted = {operation.id for operation in operations}
        new = sum(not (self._directory / f"{name}.json").exists() for name in wanted)
        if pending + new > self._max_files:
            raise StateError(
                f"outbox {self._directory} holds {pending} operations the coordinator has not taken; "
                "start the consumer or delete the handled files"
            )

    def send(self, operation: Operation) -> None:
        write_json(self._directory / f"{operation.id}.json", operation_record(operation))


def operation_record(operation: Operation) -> dict[str, object]:
    return {
        "id": operation.id,
        "action": operation.action,
        "request_id": operation.request_id,
        "cause": operation.cause,
        "project": operation.project,
        "title": operation.title,
        "text": operation.text,
        "done_when": operation.done_when,
        "priority": operation.priority,
        "regression": operation.regression,
        "previous_request_id": operation.previous_request_id,
    }
