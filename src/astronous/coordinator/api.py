"""Finds the operation behind a method and a path, and turns every refusal into an answer. Knows no socket."""

import logging
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, BinaryIO
from urllib.parse import unquote

from astronous.common.errors import AstronousError, ConfigError
from astronous.coordinator.errors import RefusalError, StorageError, invalid

_log = logging.getLogger(__name__)


class Role(StrEnum):
    """Who calls. The two never share a route, so an agent's machine cannot answer for a person."""

    WORKER = "worker"
    OPERATOR = "operator"


@dataclass(frozen=True)
class Call:
    method: str
    path: str
    """As it arrived, with its escapes."""
    role: Role
    query: Mapping[str, str] = field(default_factory=dict)
    body: Mapping[str, Any] = field(default_factory=dict)
    stream: BinaryIO | None = None
    """Content of an upload; `body` is empty then."""
    size: int = 0


@dataclass(frozen=True)
class Reply:
    status: int
    body: Mapping[str, Any] = field(default_factory=dict)
    file: Path | None = None
    """Sent as it is instead of `body`."""


Operation = Callable[..., Reply]
"""Receives the call and the parts of the path that the route names."""


@dataclass(frozen=True)
class Route:
    """`{name}` in the path matches one part. A slash inside a part arrives as `%2F`, as in the id of a question."""

    method: str
    path: str
    role: Role
    operation: Operation
    is_upload: bool = False

    @property
    def pattern(self) -> re.Pattern[str]:
        return re.compile(re.sub(r"\{(\w+)\}", r"(?P<\1>[^/]+)", self.path))


class Api:
    def __init__(self, routes: Iterable[Route]) -> None:
        self._routes = [(route.pattern, route) for route in routes]

    def is_upload(self, method: str, path: str) -> bool:
        return any(
            route.is_upload and route.method == method and pattern.fullmatch(path)
            for pattern, route in self._routes
        )

    def handle(self, call: Call) -> Reply:
        """Answer a call. Never raises: what went wrong is the answer."""
        try:
            return self._dispatch(call)
        except RefusalError as error:
            return refuse(error)
        except StorageError as error:
            return refuse(RefusalError(503, "storage", str(error), "Repeat the request later"))
        except ConfigError as error:
            return refuse(RefusalError(400, "configuration", str(error)))
        except AstronousError as error:
            return refuse(RefusalError(409, "state", str(error)))
        except Exception:
            _log.exception("%s %s failed", call.method, call.path)
            return refuse(
                RefusalError(500, "internal", "the coordinator failed on this request", "See its log")
            )

    def _dispatch(self, call: Call) -> Reply:
        found = [(pattern.fullmatch(call.path), route) for pattern, route in self._routes]
        matches = [(match, route) for match, route in found if match and route.role is call.role]
        for match, route in matches:
            if route.method == call.method:
                parts = {name: unquote(part) for name, part in match.groupdict().items()}
                return route.operation(call, **parts)
        if matches:
            raise RefusalError(405, "method", f"{call.path} does not take {call.method}")
        # The same answer for a path of the other role: a worker learns nothing about what exists.
        raise RefusalError(404, "not_found", f"there is no route {call.path}")


def refuse(error: RefusalError) -> Reply:
    return Reply(error.status, {"error": {"code": error.code, "message": error.message, "fix": error.fix}})


def read_text(body: Mapping[str, Any], name: str) -> str:
    value = body.get(name)
    if not isinstance(value, str) or not value:
        raise invalid(f"`{name}` must be a text that is not empty")
    return value


def read_number(query: Mapping[str, Any], name: str, highest: float) -> float:
    """Read an optional number between 0 and `highest`; a higher one is cut."""
    value = query.get(name, 0)
    try:
        number = float(value)
    except (TypeError, ValueError) as error:
        raise invalid(f"`{name}` must be a number") from error
    if not number >= 0:
        raise invalid(f"`{name}` must be 0 or more")
    return min(number, highest)
