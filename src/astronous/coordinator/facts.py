"""Answers the engine's questions from the tables. Reads only, and never guesses.

A stored fact that is not there is `absent`, because the coordinator writes it when it happens. What only a machine
can see is `unknown` until one reports it.
"""

import sqlite3
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field

from astronous.config.model import Configuration
from astronous.coordinator.batches import members_changed, ready_batch
from astronous.coordinator.jobs import FAILING
from astronous.coordinator.rows import REQUEST, SubjectRow, select_facts, select_subjects
from astronous.coordinator.slices import PLAN_RESULT, is_broad
from astronous.engine.facts import Fact, FactStatus, declared_job
from astronous.engine.flow import Flow
from astronous.engine.state.settings import Settings
from astronous.quality.merge_train.settings import Settings as TrainSettings

IDLE_AFTER_S = 900.0
_SEEN_BY_MACHINES = frozenset({"git.merged"})


@dataclass
class FactReader:
    """Collects the facts of one cycle. Subjects it needs besides the due ones are read once."""

    connection: sqlite3.Connection
    configuration: Configuration
    flows: Mapping[str, Flow]
    states: Mapping[str, Settings]
    train: TrainSettings
    now: float
    has_waiting: Callable[[], bool]
    """Whether any subject waits for a place."""
    rows: dict[str, SubjectRow] = field(default_factory=dict)
    _stored: dict[str, Fact] = field(default_factory=dict)

    def collect(self, keys: Iterable[str]) -> dict[str, Fact]:
        """Return a fact for every key `<subject>/<name>`."""
        keys = sorted(keys)
        self._load_related()
        self._stored = select_facts(self.connection, sorted({*keys, *self._supporting_keys()}))
        return {key: self._read(*key.rsplit("/", 1)) for key in keys}

    def _load_related(self) -> None:
        related = {name for row in self.rows.values() for name in row.state.get("depends_on", ())}
        related |= {member["id"] for row in self.rows.values() for member in row.members}
        self.rows |= select_subjects(self.connection, sorted(related - self.rows.keys()))

    def _supporting_keys(self) -> set[str]:
        keys = {f"project/{row.project}/base.commit" for row in self.rows.values()}
        for row in self.rows.values():
            keys |= {f"{row.id}/verdict.{role}" for role in self._reviewers(row)}
            keys.add(f"{row.id}/{PLAN_RESULT}")
        return keys

    def _read(self, subject: str, name: str) -> Fact:
        compute = self._computed().get(name)
        if compute:
            return compute(subject)
        if job := declared_job(name):
            return self._known(job in self.configuration.projects[self.rows[subject].project].gates)
        missing = FactStatus.UNKNOWN if name in _SEEN_BY_MACHINES else FactStatus.ABSENT
        return self._stored.get(f"{subject}/{name}") or Fact(status=missing, reason="nobody reported it")

    def _computed(self) -> dict[str, Callable[[str], Fact]]:
        return {
            "plan.status": self._plan_status,
            "dependencies.open": self._open_dependencies,
            "dependencies.cancelled": self._cancelled_dependencies,
            "review.missing": self._missing_reviews,
            "review.result": self._review_result,
            "members.changed": self._members_changed,
            "base.current": self._base_current,
            "batch_plan.ready": self._ready_batch,
            "message.overdue": self._message_overdue,
            "machine.idle": self._idle_machine,
            "quota.exhausted": self._exhausted_quota,
            "flow.problem": self._flow_problem,
        }

    def _known(self, value: object, basis: str = "", reason: str = "") -> Fact:
        return Fact(value, observed_at=self.now, basis=basis, reason=reason)  # type: ignore[arg-type]

    def _plan_status(self, subject: str) -> Fact:
        row = self.rows[subject]
        basis = f"r{row.round}"
        if not row.plan.get("done_when"):
            return self._known("refused", basis, "it does not say when it is done")
        # A flow from before the planner has no way out for a broad request.
        has_planner = PLAN_RESULT in self.flows[row.project].facts
        is_planned = f"{subject}/{PLAN_RESULT}" in self._stored
        if has_planner and not is_planned and is_broad(row, self.configuration.rules.get("decomposer")):
            return self._known("broad", basis)
        return self._known("accepted", basis)

    def _open_dependencies(self, subject: str) -> Fact:
        done = self.states[self.rows[subject].project].roles.done
        return self._known(
            [name for name, row in self._dependencies(subject) if row is None or row.stage != done]
        )

    def _cancelled_dependencies(self, subject: str) -> Fact:
        cancelled = self.states[self.rows[subject].project].roles.cancelled
        return self._known(
            [name for name, row in self._dependencies(subject) if row and row.stage == cancelled]
        )

    def _dependencies(self, subject: str) -> list[tuple[str, SubjectRow | None]]:
        return [(name, self.rows.get(name)) for name in self.rows[subject].state["depends_on"]]

    def _reviewers(self, row: SubjectRow) -> tuple[str, ...]:
        return self.configuration.projects[row.project].reviewers if row.kind == REQUEST else ()

    def _verdicts(self, row: SubjectRow) -> dict[str, Fact]:
        """Return the verdict of each role that judged the present commit."""
        found = {role: self._stored.get(f"{row.id}/verdict.{role}") for role in self._reviewers(row)}
        return {
            role: fact for role, fact in found.items() if fact and row.commit and fact.basis == row.commit
        }

    def _missing_reviews(self, subject: str) -> Fact:
        row = self.rows[subject]
        given = self._verdicts(row)
        return self._known([role for role in self._reviewers(row) if role not in given], row.commit)

    def _review_result(self, subject: str) -> Fact:
        row = self.rows[subject]
        given = self._verdicts(row)
        if len(given) < len(self._reviewers(row)):
            return Fact(status=FactStatus.ABSENT, reason="a reviewer still owes a verdict")
        values = {fact.value for fact in given.values()}
        result = next((value for value in ("changes", "unsure") if value in values), "approve")
        reason = "\n".join(f"[{role}] {fact.reason}" for role, fact in given.items() if fact.reason)
        return self._known(result, row.commit, reason)

    def _members_changed(self, subject: str) -> Fact:
        return self._known(members_changed(self.rows[subject], self.rows))

    def _base_current(self, subject: str) -> Fact:
        row = self.rows[subject]
        base = self._stored.get(f"project/{row.project}/base.commit")
        if not base or not row.record.get("base"):
            return Fact(status=FactStatus.UNKNOWN, reason="the base commit is not known yet")
        return self._known(base.value == row.record["base"], row.commit)

    def _ready_batch(self, subject: str) -> Fact:
        project = subject.partition("/")[2]
        return ready_batch(self.connection, project, self.flows[project], self.train, self.now)

    def _flow_problem(self, subject: str) -> Fact:
        """Say that the flow in the file is not the one that decides; each new flow is one episode."""
        project = subject.partition("/")[2]
        name = self.configuration.projects[project].flow
        configured = self.configuration.flows[name]
        if configured.hash == self.flows[project].hash:
            return self._known("", configured.hash)
        return self._known(f"{name} changed; `astronous activate {name}` lets it decide", configured.hash)

    def _message_overdue(self, subject: str) -> Fact:
        query = (
            "SELECT job_key FROM messages JOIN jobs ON jobs.key = job_key WHERE jobs.subject = ? "
            "AND jobs.status = 'leased' AND read_at IS NULL AND overdue_at > 0 AND overdue_at <= ? LIMIT 1"
        )
        row = self.connection.execute(query, (subject, self.now)).fetchone()
        return self._known(True, row["job_key"]) if row else Fact(status=FactStatus.ABSENT)

    def _idle_machine(self, subject: str) -> Fact:
        """Report a paid machine that does nothing, once per idle period."""
        name = subject.partition("/")[2]
        query = (
            "SELECT lease_until, (SELECT max(ended_at) FROM jobs WHERE machine = machines.id AND ended_at > 0) AS ended, "
            "EXISTS (SELECT 1 FROM jobs WHERE machine = machines.id AND status = 'queued') "
            "OR EXISTS (SELECT 1 FROM jobs WHERE machine = machines.id AND status = 'leased') AS open "
            "FROM machines WHERE id = ?"
        )
        row = self.connection.execute(query, (name,)).fetchone()
        if not row or row["lease_until"] <= self.now or row["open"]:
            return Fact(status=FactStatus.ABSENT)
        since = row["ended"] or 0.0
        if not since or self.now - since < IDLE_AFTER_S:
            return Fact(status=FactStatus.ABSENT)
        return self._known("work_waiting" if self.has_waiting() else "no_work", f"idle-{int(since)}")

    def _exhausted_quota(self, subject: str) -> Fact:
        """Tell when every enabled account of a provider has reached its quota."""
        accounts = self.configuration.accounts
        provider = accounts[subject.partition("/")[2]].provider
        names = [item.name for item in accounts.values() if item.provider == provider and item.enabled]
        paused = {
            row["id"]: row["paused_until"]
            for row in self.connection.execute(
                # One paused for failing already has its question.
                "SELECT id, paused_until FROM accounts WHERE paused_until > ? AND reason NOT LIKE ?",
                (self.now, f"{FAILING}%"),
            )
        }
        if not names or not all(name in paused for name in names):
            return Fact(status=FactStatus.ABSENT)
        reset = min(paused[name] for name in names)
        return self._known(True, f"{provider}-{int(reset)}", f"every account of {provider} is paused")
