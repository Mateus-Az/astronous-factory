"""The JSON form of what the engine decided and why. The same values always give the same bytes."""

import json
from collections.abc import Iterable, Mapping
from typing import Any

from astronous.engine.actions import Action, ActionKind
from astronous.engine.facts import Fact, FactStatus
from astronous.engine.subjects import State, Subject, Work, WorkStatus


def encode(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=_plain)


def decode_action(text: str) -> Action:
    values = json.loads(text)
    tuples = {name: tuple(values[name]) for name in ("wake_on", "facts")}
    return Action(**{**values, **tuples, "kind": ActionKind(values["kind"])})


def decode_facts(text: str) -> dict[str, Fact]:
    values: Mapping[str, Any] = json.loads(text)
    return {key: Fact(**{**fact, "status": FactStatus(fact["status"])}) for key, fact in values.items()}


def decode_state(text: str) -> State:
    values = json.loads(text)
    return State(tuple(_subject(item) for item in values["subjects"]), values["reserved"])


def _subject(values: Mapping[str, Any]) -> Subject:
    work = tuple(Work(**{**item, "status": WorkStatus(item["status"])}) for item in values["work"])
    return Subject(
        **{**values, "areas": tuple(values["areas"]), "work": work, "issued": frozenset(values["issued"])}
    )


def _plain(value: Any) -> Any:
    if isinstance(value, frozenset):
        return sorted(value)
    if isinstance(value, Iterable):
        raise TypeError(f"{type(value).__name__} has no stable JSON form")
    return vars(value)
