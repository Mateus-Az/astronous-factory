"""Keeps the links between requests and host objects, and how far the host was read. One file per project."""

from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path

from astronous.common.errors import StateError
from astronous.common.files import read_json, write_json
from astronous.delivery.host.model import Link

VERSION = 1


@dataclass
class State:
    cursor: Mapping[str, str] = field(default_factory=dict)
    links: dict[str, Link] = field(default_factory=dict)
    failures: int = 0
    retry_at: float = 0.0


class StateFile:
    # LIMIT: the whole file is rewritten when something changed; split it by request above some 50,000 links.
    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> State:
        """Return the stored state, or an empty one the first time.

        Raises:
            StateError: The file is damaged or from another version. It is never read as empty.
        """
        raw = read_json(self.path)
        if raw is None:
            return State()
        try:
            if raw["version"] != VERSION:
                raise ValueError(f"version {raw['version']}")
            links = {name: _link(name, item) for name, item in raw["links"].items()}
            return State(dict(raw["cursor"]), links, int(raw["failures"]), float(raw["retry_at"]))
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            raise StateError(
                f"{self.path} is damaged ({error}); restore it, or move it away: the host is then read again from the "
                "start and nothing is sent twice"
            ) from error

    def save(self, state: State) -> None:
        links = {name: {k: v for k, v in asdict(link).items() if v} for name, link in state.links.items()}
        write_json(
            self.path,
            {
                "version": VERSION,
                "cursor": dict(state.cursor),
                "links": links,
                "failures": state.failures,
                "retry_at": state.retry_at,
            },
        )


def _link(name: str, item: Mapping[str, object]) -> Link:
    values = {**item, "pushes": tuple(item.get("pushes", ()))}  # type: ignore[arg-type]
    link = Link(**values)  # type: ignore[arg-type]
    if link.request != name:
        raise ValueError(f"{name} holds the link of {link.request}")
    return link
