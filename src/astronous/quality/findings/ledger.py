"""Keeps rounds, answers and opinions in one SQLite file, and measures reviewers from them."""

import json
import sqlite3
from collections.abc import Iterator, Mapping, Sequence
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from astronous.common.clock import Clock
from astronous.common.errors import StateError
from astronous.quality.findings.advice import PLAN
from astronous.quality.findings.errors import FindingError
from astronous.quality.findings.history import History, Round
from astronous.quality.findings.model import CONFIRMED, JOINED, PERSON, REFUSED, REJECTED, Opinion, Outcome

_DAY_S = 86400
_MAX_ROUNDS = 100
_LOCK_WAIT_S = 30
_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS rounds (number INTEGER PRIMARY KEY AUTOINCREMENT, request TEXT NOT NULL,"
    " commit_id TEXT NOT NULL, facts TEXT NOT NULL, document TEXT NOT NULL, at REAL NOT NULL,"
    " UNIQUE (request, commit_id))",
    "CREATE TABLE IF NOT EXISTS scores (round INTEGER NOT NULL REFERENCES rounds(number) ON DELETE CASCADE,"
    " reviewer TEXT NOT NULL, provider TEXT NOT NULL, status TEXT NOT NULL, count INTEGER NOT NULL)",
    "CREATE INDEX IF NOT EXISTS scores_by_round ON scores (round)",
    "CREATE TABLE IF NOT EXISTS answers (request TEXT NOT NULL, evidence TEXT NOT NULL, person TEXT NOT NULL,"
    " reason TEXT NOT NULL, at REAL NOT NULL, PRIMARY KEY (request, evidence))",
    "CREATE TABLE IF NOT EXISTS plans (request TEXT NOT NULL, plan TEXT NOT NULL, document TEXT NOT NULL,"
    " at REAL NOT NULL, PRIMARY KEY (request, plan))",
)


@dataclass(frozen=True)
class Score:
    """How the findings of one reviewer ended. `confirmed_share` is None until one was confirmed or turned down."""

    reviewer: str
    provider: str
    confirmed: int
    turned_down: int
    other: int

    @property
    def confirmed_share(self) -> float | None:
        judged = self.confirmed + self.turned_down
        return round(self.confirmed / judged, 3) if judged else None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self) | {"confirmed_share": self.confirmed_share}


class Ledger:
    """Every method is one transaction, so a crash leaves the round whole or absent."""

    def __init__(self, path: Path, clock: Clock, keep_days: int) -> None:
        self._path = path
        self._clock = clock
        self._keep_s = keep_days * _DAY_S

    def history(self, request: str, commit: str) -> History:
        """Return what came before the round of `commit`, the newest rounds first in memory and bounded."""
        with self._open() as database:
            own = database.execute(
                "SELECT number FROM rounds WHERE request = ? AND commit_id = ?", (request, commit)
            ).fetchone()
            rows = database.execute(
                "SELECT document FROM rounds WHERE request = ? AND number < ? ORDER BY number DESC LIMIT ?",
                (request, own[0] if own else 1 << 62, _MAX_ROUNDS),
            ).fetchall()
            answers = database.execute(
                "SELECT evidence FROM answers WHERE request = ?", (request,)
            ).fetchall()
        return History([json.loads(row[0]) for row in rows], frozenset(row[0] for row in answers))

    def stored(self, request: str, commit: str, facts: str) -> Round | None:
        """Return the round of `commit` when it was settled from the same facts."""
        with self._open() as database:
            row = database.execute(
                "SELECT document FROM rounds WHERE request = ? AND commit_id = ? AND facts = ?",
                (request, commit, facts),
            ).fetchone()
        return json.loads(row[0]) if row else None

    def save(self, outcome: Outcome, facts: str) -> None:
        """Store a round, replace an earlier one of the same commit, and drop what is older than the limit."""
        now = self._clock()
        document = json.dumps(outcome.to_dict())
        with self._open() as database:
            number = database.execute(
                "INSERT INTO rounds (request, commit_id, facts, document, at) VALUES (?, ?, ?, ?, ?)"
                " ON CONFLICT (request, commit_id) DO UPDATE SET facts = excluded.facts,"
                " document = excluded.document, at = excluded.at RETURNING number",
                (outcome.request, outcome.commit, facts, document, now),
            ).fetchone()[0]
            database.execute("DELETE FROM scores WHERE round = ?", (number,))
            database.executemany(
                "INSERT INTO scores VALUES (?, ?, ?, ?, ?)",
                [(number, *who, count) for who, count in _count(outcome).items()],
            )
            for table in ("rounds", "answers", "plans"):
                database.execute(f"DELETE FROM {table} WHERE at < ?", (now - self._keep_s,))

    def answer(self, request: str, finding_id: str, person: str, reason: str) -> None:
        """Close a finding: the same evidence does not bring it back.

        Raises:
            FindingError: No recent round of the request has the finding.
        """
        with self._open() as database:
            rows = database.execute(
                "SELECT document FROM rounds WHERE request = ? ORDER BY number DESC LIMIT ?",
                (request, _MAX_ROUNDS),
            )
            evidence = next(
                filter(None, (_evidence_of(json.loads(row[0]), finding_id) for row in rows)), None
            )
            if not evidence:
                raise FindingError(
                    f"request {request} has no checked finding {finding_id}; see its last outcome"
                )
            database.executemany(
                "INSERT OR REPLACE INTO answers VALUES (?, ?, ?, ?, ?)",
                [(request, item, person, reason, self._clock()) for item in evidence],
            )

    def plan(self, request: str, plan: str) -> Opinion | None:
        with self._open() as database:
            row = database.execute(
                "SELECT document FROM plans WHERE request = ? AND plan = ?", (request, plan)
            ).fetchone()
        return Opinion(**json.loads(row[0])) if row else None

    def save_plan(self, request: str, plan: str, opinion: Opinion) -> None:
        assert opinion.purpose == PLAN
        with self._open() as database:
            database.execute(
                "INSERT OR REPLACE INTO plans VALUES (?, ?, ?, ?)",
                (request, plan, json.dumps(asdict(opinion)), self._clock()),
            )

    def scores(self, days: int) -> list[Score]:
        """Measure each reviewer over the last `days`."""
        with self._open() as database:
            rows = database.execute(
                "SELECT reviewer, provider, status, SUM(count) FROM scores JOIN rounds ON round = number"
                " WHERE at >= ? GROUP BY reviewer, provider, status ORDER BY reviewer, provider",
                (self._clock() - days * _DAY_S,),
            ).fetchall()
        counts: dict[tuple[str, str], dict[str, int]] = {}
        for reviewer, provider, status, count in rows:
            counts.setdefault((reviewer, provider), {})[status] = count
        return [_score(reviewer, provider, found) for (reviewer, provider), found in counts.items()]

    @contextmanager
    def _open(self) -> Iterator[sqlite3.Connection]:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with closing(sqlite3.connect(self._path, timeout=_LOCK_WAIT_S, isolation_level=None)) as database:
                database.execute("PRAGMA foreign_keys = ON")
                database.execute("BEGIN IMMEDIATE")
                for statement in _SCHEMA:
                    database.execute(statement)
                yield database
                database.execute("COMMIT")
        except sqlite3.Error as error:
            raise StateError(
                f"cannot use {self._path}: {error}; if it is damaged, restore a backup or move it away"
            ) from error


def _count(outcome: Outcome) -> Mapping[tuple[str, str, str], int]:
    counts: dict[tuple[str, str, str], int] = {}
    for item in outcome.items:
        for member in item.members:
            status = item.status if member.status in (CONFIRMED, JOINED) else member.status
            key = (member.reviewer, member.provider, status)
            counts[key] = counts.get(key, 0) + 1
    return counts


def _evidence_of(document: Round, finding_id: str) -> Sequence[str]:
    return [
        member["evidence"]
        for item in document["items"]
        if item["id"] == finding_id
        for member in item["members"]
        if member["evidence"]
    ]


def _score(reviewer: str, provider: str, found: Mapping[str, int]) -> Score:
    confirmed = found.get(CONFIRMED, 0) + found.get(PERSON, 0)
    turned_down = found.get(REJECTED, 0) + found.get(REFUSED, 0)
    return Score(reviewer, provider, confirmed, turned_down, sum(found.values()) - confirmed - turned_down)
