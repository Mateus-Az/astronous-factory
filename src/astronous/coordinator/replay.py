"""Decides again from the journal, to prove that a stored decision follows from its stored facts. Changes nothing."""

import sqlite3
from typing import Any

from astronous.coordinator.activation import read_flow
from astronous.coordinator.intake import EDIT
from astronous.coordinator.ledger import read_record
from astronous.coordinator.nearness import NOTE
from astronous.coordinator.queries import explain
from astronous.engine.decide import decide
from astronous.engine.records import decode_facts, decode_state, encode


def replay(connection: sqlite3.Connection, request: str) -> dict[str, Any]:
    """Return each decision about a request and its batches, and whether the same facts still give the same actions."""
    explained = explain(connection, request)
    wanted = {
        (item["id"], item["subject"])
        for items in explained.values()
        for item in items
        if item["action"] not in (EDIT, NOTE)  # A person made it, so there is nothing to decide again.
    }
    return {"items": [_decide_again(connection, number, subject) for number, subject in sorted(wanted)]}


def _decide_again(connection: sqlite3.Connection, number: int, subject: str) -> dict[str, Any]:
    record = read_record(connection, number)
    (item,) = (
        item
        for item in record["decisions"]
        if f"{item['subject']['kind']}/{item['subject']['id']}" == subject
    )
    state = decode_state(encode({"subjects": [item["subject"]], "reserved": item["reserved"]}))
    actions = decide(
        read_flow(connection, item["flow"]), state, decode_facts(encode(item["facts"])), record["now"]
    )
    return {
        "id": number,
        "at": record["now"],
        "subject": subject,
        "rules": [action["rule"] for action in item["actions"]],
        "same": encode(actions) == encode(item["actions"]),
    }
