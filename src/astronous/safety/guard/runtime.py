"""Wires policy, scope files, the denial log and the clock around the pure engine. Fails open on its own errors."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from astronous.common.clock import Clock, system_clock
from astronous.common.errors import AstronousError
from astronous.safety.guard import insistence, store
from astronous.safety.guard.context import Resolver
from astronous.safety.guard.engine import evaluate
from astronous.safety.guard.model import Decision, Event, Violation
from astronous.safety.guard.policy import Policy, load_policy

DISABLE_VARIABLE = "ASTRONOUS_GUARD"
"""Set to `0` to switch the guard off for a process."""


class Guard:
    """Judges events with the user's policy.

    A failure inside the guard (bad event, unreadable policy or scope file) allows the action and says why in
    `internal_error`: a broken guard must not stop the whole factory. A wrong *rule* is handled by observe mode.
    """

    def __init__(
        self,
        environ: Mapping[str, str] = os.environ,
        clock: Clock = system_clock,
        resolve_real: Resolver = os.path.realpath,
        policy: Policy | None = None,
    ) -> None:
        self.environ = environ
        self._clock = clock
        self._resolve_real = resolve_real
        self._policy = policy

    def policy(self) -> Policy:
        """Return the policy, reading the user's file once.

        Raises:
            ConfigError: The user's `guard.yaml` is not valid.
        """
        if self._policy is None:
            self._policy = load_policy(self.environ)
        return self._policy

    def judge(self, raw: object) -> Decision:
        """Decide one event given as decoded JSON. Reads files; writes nothing."""
        return self._judge(raw)[1]

    def check(self, raw: object) -> Decision:
        """Decide one event, then record denials and observe-mode hits and mark an insistent agent."""
        event, decision = self._judge(raw)
        if event is None or (decision.violation is None and not decision.observed):
            return decision
        try:
            return self._record(event, decision)
        except (AstronousError, OSError) as error:
            return replace(decision, internal_error=f"{type(error).__name__}: {error}")

    def _judge(self, raw: object) -> tuple[Event | None, Decision]:
        try:
            policy = self.policy()
            if self.environ.get(DISABLE_VARIABLE) == "0" or not policy.enabled:
                return None, Decision(allowed=True, reason="guard switched off")
            event = self._with_factory_scope(Event.from_mapping(raw))
            return event, evaluate(event, policy, self._resolve_real)
        except Exception as error:  # fail open, but never silently: the error travels in the decision
            return None, Decision(
                allowed=True,
                reason="internal error; failed open",
                internal_error=f"{type(error).__name__}: {error}",
            )

    def _with_factory_scope(self, event: Event) -> Event:
        """Prefer the scope and role the factory wrote for the task: text in the event is data, not authority."""
        written = store.load_task_scope(event.task, self.environ)
        environment = event.environment if event.environment is not None else self.environ
        if written is None:
            return replace(event, environment=environment)
        scope, role = written
        return replace(event, scope=scope, role=role, environment=environment)

    def _record(self, event: Event, decision: Decision) -> Decision:
        policy = self.policy()
        now = self._clock()
        subject = store.short(event.command or event.path)
        records = [_log_entry(now, event, item, subject, simulated=True) for item in decision.observed]
        insistent = False
        if decision.violation is not None:
            records.append(_log_entry(now, event, decision.violation, subject, simulated=False))
            insistent = self._is_insistent(event, decision.violation, now)
        if policy.log_denials and records:
            store.append_records(self.environ, records)
        return replace(decision, insistent=insistent)

    def _is_insistent(self, event: Event, violation: Violation, now: float) -> bool:
        policy = self.policy()
        if not policy.log_denials or not event.task:
            return False
        counts = insistence.count_recent(
            store.read_recent_records(self.environ), policy.insistence_window_seconds, now
        )
        return insistence.is_insistent(counts, event.task, violation.rule, policy.insistence_count)

    def insistent_tasks(self, window_seconds: int | None = None) -> list[dict[str, Any]]:
        """List the tasks denied the same rule at least `insistence_count` times inside the window."""
        policy = self.policy()
        counts = insistence.count_recent(
            store.read_recent_records(self.environ),
            window_seconds or policy.insistence_window_seconds,
            self._clock(),
        )
        return [
            {"task": task, "rule": rule, "denials": total}
            for (task, rule), total in sorted(counts.items())
            if total >= policy.insistence_count
        ]


def _log_entry(
    now: float, event: Event, violation: Violation, subject: str, *, simulated: bool
) -> dict[str, Any]:
    return {
        "ts": int(now),
        "task": event.task,
        "command": subject,
        "rule": violation.rule,
        "target": store.short(violation.target),
        "simulated": simulated,
    }
