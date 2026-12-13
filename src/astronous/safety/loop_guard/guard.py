"""The guard as the rest of the factory uses it: record steps, check history, check the next call.

It wires parsing, storage and rules together and never stops a process; the caller acts on the verdict. It fails open: when
its own state or git cannot be read, the verdict is "follow" with the reason in `diagnostic`.
"""

import time
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path

from astronous.common.clock import Clock
from astronous.common.errors import AdapterError, AstronousError, StateError
from astronous.safety.loop_guard.config import Config
from astronous.safety.loop_guard.memory import AgentState
from astronous.safety.loop_guard.model import Event, Verdict, Worktree
from astronous.safety.loop_guard.rules import Evaluation, Observation, evaluate
from astronous.safety.loop_guard.steps import make_step
from astronous.safety.loop_guard.store import StateStore
from astronous.safety.loop_guard.worktree import fingerprint as git_fingerprint

Fingerprinter = Callable[[Path, Sequence[str]], str]


class LoopGuard:
    def __init__(
        self,
        store: StateStore,
        config: Config,
        clock: Clock = time.time,
        fingerprint: Fingerprinter = git_fingerprint,
    ) -> None:
        self._store = store
        self._config = config
        self._clock = clock
        self._fingerprint = fingerprint

    def record(self, event: Event) -> Verdict:
        """Add a finished tool call to the agent's window. Always answers "follow"."""
        if not self._config.enabled:
            return Verdict(diagnostic="disabled")
        try:
            step = make_step(event, self._config, self._clock())
            with self._store.exclusive(event.agent_id):
                state, note = self._load(event)
                steps = (*state.steps, step)[-self._config.window :]
                memory = replace(state.memory, total_steps=state.memory.total_steps + 1)
                self._store.save(event.agent_id, AgentState(steps, memory))
            self._store.clean_when_due(self._config.retention_days)
        except (AstronousError, OSError) as error:
            return Verdict(diagnostic=f"record failed, following: {error}")
        return Verdict(diagnostic=note or "recorded")

    def check(self, event: Event, worktree: Path | None = None) -> Verdict:
        """Judge the agent's recent history. Only the identity and the flags of `event` are used."""
        return self._judge(event, worktree, announced=False)

    def precheck(self, event: Event, worktree: Path | None = None) -> Verdict:
        """Judge the history together with the call the agent is about to make; a pointless repeat is blocked.

        An event without a tool has no call to block and is judged like `check`.
        """
        return self._judge(event, worktree, announced=bool(event.tool))

    def finish(self, task: str) -> None:
        """Forget the resumption counts of a task whose error was overcome."""
        self._store.forget_task(task)

    def _load(self, event: Event) -> tuple[AgentState, str]:
        try:
            return self._store.load(event.agent_id), ""
        except StateError as error:
            return AgentState(), f"state unreadable, started over: {error}"

    def _judge(self, event: Event, worktree: Path | None, *, announced: bool) -> Verdict:
        if not self._config.enabled:
            return Verdict(diagnostic="disabled")
        try:
            return self._judge_unguarded(event, worktree, announced)
        except (AstronousError, OSError) as error:
            return Verdict(diagnostic=f"check failed, following: {error}")

    def _judge_unguarded(self, event: Event, worktree: Path | None, announced: bool) -> Verdict:
        now = event.at or self._clock()
        # Git may take seconds, so it is asked before the state is locked.
        place, worktree_note = self._inspect(event, worktree)
        with self._store.exclusive(event.agent_id):
            state, note = self._load(event)
            observation = Observation(
                now=now,
                next_call=make_step(event, self._config, now) if announced else None,
                read_only=event.read_only,
                waiting=event.waiting,
                worktree=place,
                prior_cycles=self._prior_cycles(event, state),
            )
            outcome = evaluate(state.steps, state.memory, observation, self._config)
            self._store.save(event.agent_id, replace(state, memory=outcome.memory))
        self._count_new_cycle(event, outcome)
        notes = " ".join(text for text in (note, worktree_note) if text)
        return replace(outcome.verdict, diagnostic=notes)

    def _inspect(self, event: Event, worktree: Path | None) -> tuple[Worktree | None, str]:
        if worktree is None:
            return (Worktree("", True, event.diff_signature), "") if event.diff_signature else (None, "")
        exists = worktree.is_dir()
        if event.diff_signature or not exists:
            return Worktree(str(worktree), exists, event.diff_signature), ""
        try:
            return Worktree(str(worktree), True, self._fingerprint(worktree, self._config.notes_files)), ""
        except AdapterError as error:
            return Worktree(str(worktree), True), f"worktree not fingerprinted: {error}"

    def _prior_cycles(self, event: Event, state: AgentState) -> dict[str, int]:
        """Resumptions that ended on each error before this run: the stored count minus this run's own."""
        stored = self._store.cycles(event.task, self._config.cycle_validity_hours)
        own = set(state.memory.counted_errors)
        return {error: count - (1 if error in own else 0) for error, count in stored.items()}

    def _count_new_cycle(self, event: Event, outcome: Evaluation) -> None:
        if outcome.new_cycle_error:
            self._store.count_cycle(event.task, outcome.new_cycle_error, self._config.cycle_validity_hours)
