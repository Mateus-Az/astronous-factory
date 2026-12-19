"""Removes what nobody needs any more, a little at a time: old decisions, and evidence of work that ended long ago."""

import sqlite3
from collections.abc import Mapping

from astronous.coordinator.rows import OPEN
from astronous.coordinator.store import Change

JOURNAL_DAYS = 14
EVIDENCE_DAYS = 30
SLICE = 500
_DAY = 86400.0


def remove_old(change: Change) -> tuple[int, list[str]]:
    """Remove one slice; return how many rows went and the evidence files that no job refers to any more."""
    connection = change.connection
    horizon = {"journal": change.now - JOURNAL_DAYS * _DAY, "evidence": change.now - EVIDENCE_DAYS * _DAY}
    files = _remove_evidence(connection, horizon["evidence"])
    return _remove_journal(connection, horizon) + len(files), files


def _remove_journal(connection: sqlite3.Connection, horizon: Mapping[str, float]) -> int:
    query = "SELECT id FROM journal WHERE at < ? ORDER BY id LIMIT ?"
    old = [(row["id"],) for row in connection.execute(query, (horizon["journal"], SLICE))]
    connection.executemany("DELETE FROM decisions WHERE journal_id = ?", old)
    connection.executemany("DELETE FROM journal WHERE id = ?", old)
    return len(old)


def _remove_evidence(connection: sqlite3.Connection, horizon: float) -> list[str]:
    """Forget the evidence of subjects that ended before the horizon; a file another job still shows stays."""
    query = (
        "SELECT job_key, name, variant, sha256 FROM evidence JOIN jobs ON jobs.key = job_key "
        "JOIN subjects ON subjects.id = jobs.subject "
        f"WHERE subjects.ended = 1 AND subjects.since < ? AND jobs.status NOT IN {OPEN} LIMIT ?"
    )
    rows = connection.execute(query, (horizon, SLICE)).fetchall()
    keys = [(row["job_key"], row["name"], row["variant"]) for row in rows]
    connection.executemany("DELETE FROM evidence WHERE job_key = ? AND name = ? AND variant = ?", keys)
    hashes = sorted({row["sha256"] for row in rows})
    in_use = "SELECT 1 FROM evidence WHERE sha256 = ?"
    return [sha256 for sha256 in hashes if not connection.execute(in_use, (sha256,)).fetchone()]
