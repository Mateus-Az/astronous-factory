"""The merge train's use cases: plan, assemble, resume, approve and reject. Git decides what has landed."""

from collections.abc import Callable, Sequence
from contextlib import ExitStack
from dataclasses import dataclass, replace
from enum import IntEnum
from pathlib import Path

from astronous.common.clock import Clock
from astronous.common.errors import AdapterError
from astronous.quality.merge_train.errors import MergeTrainError
from astronous.quality.merge_train.git import Repository
from astronous.quality.merge_train.model import (
    Batch,
    BatchState,
    Branch,
    Candidate,
    Ejection,
    EjectionKind,
)
from astronous.quality.merge_train.planner import Plan
from astronous.quality.merge_train.runner import Runner
from astronous.quality.merge_train.settings import Settings
from astronous.quality.merge_train.stacking import to_branch, without
from astronous.quality.merge_train.store import Store
from astronous.quality.merge_train.testing import BatchRun, Tools
from astronous.quality.merge_train.yard import Yard


class ExitCode(IntEnum):
    DONE = 0
    REFUSED = 1
    MACHINE_FAILED = 2
    """Running the same command again resumes."""
    WAITING_FOR_APPROVAL = 3


@dataclass(frozen=True)
class Outcome:
    code: ExitCode
    message: str
    batch: Batch | None = None


class MergeTrain:
    def __init__(
        self,
        settings: Settings,
        state_dir: Path,
        candidates: Callable[[], Sequence[Candidate]],
        runner: Runner,
        clock: Clock,
    ) -> None:
        self._settings = settings
        self._candidates = candidates
        self._store = Store(state_dir, clock)
        self._repository = Repository(settings.repository, settings.remote, settings.target)
        self._tools = Tools(self._repository, self._store, runner, settings, clock)
        self._yard = Yard(settings, self._store, self._repository, candidates)

    def plan(self) -> Plan:
        """Say what would enter now and why the rest waits. Changes no batch."""
        # Two fetches of the same reference at once refuse each other.
        with self._store.train_lock():
            return self._yard.plan(self._repository.fetch_target())

    def recent(self, count: int) -> tuple[Batch, ...]:
        return self._store.recent(count)

    def get(self, number: int) -> Batch:
        return self._store.get(number)

    def assemble(self, lane: int | None = None) -> Outcome:
        """Continue a batch that stopped or went stale, or else start a new one; then work on it until it stops.

        Call it once per lane, at any time: it returns at once when there is nothing to do. It never moves the
        target branch.
        """
        if lane is not None and not 1 <= lane <= self._settings.max_lanes:
            raise MergeTrainError(f"there is no lane {lane}; max_lanes is {self._settings.max_lanes}")
        lanes = [lane] if lane else list(range(1, self._settings.max_lanes + 1))
        with ExitStack() as hold:
            with self._store.train_lock():
                target = self._yard.settle()
                batch = self._unfinished(target, lanes, hold) or self._next_batch(target, lanes, hold)
                if isinstance(batch, Outcome):
                    return batch
                batch = self._start(batch, target)
            return self._work(batch)

    def resume(self, number: int) -> Outcome:
        """Continue one batch. On a held batch, this is a person's decision to try the same work again."""
        with ExitStack() as hold:
            with self._store.train_lock():
                target = self._yard.settle()
                batch = self._store.get(number)
                if self._store.is_closed(number) or not self._yard.needs_work(batch, target):
                    return Outcome(
                        ExitCode.REFUSED, f"batch {number} is {batch.state}; nothing to resume", batch
                    )
                lanes = [batch.lane] if batch.is_open else self._yard.free_lanes()
                lane = self._claim(lanes, hold)
                if not lane:
                    return Outcome(
                        ExitCode.REFUSED, f"no free lane for batch {number}; try again later", batch
                    )
                self._yard.require_not_travelling(batch)
                batch = self._start(replace(self._store.get(number), lane=lane), target)
            return self._work(batch)

    def approve(self, number: int, by: str = "") -> Outcome:
        """Advance the target to the tested head, fast-forward only. Without a name, only say what would happen.

        Branches that were withdrawn, or delivered again, since the batch was formed leave it first; the rest
        must be assembled and approved again.
        """
        with ExitStack() as hold, self._store.train_lock():
            target = self._yard.settle()
            batch = self._store.get(number)
            if batch.state is BatchState.LANDED:
                if not self._repository.is_ancestor(batch.head, target):
                    return Outcome(
                        ExitCode.REFUSED, "it landed, and was taken out of the target later", batch
                    )
                return Outcome(ExitCode.DONE, "already in the target", batch)
            problem = self._approval_problem(batch, target)
            if problem:
                return Outcome(ExitCode.REFUSED, problem, batch)
            withdrawn = self._withdrawn(batch)
            names = ", ".join(item.id for item in withdrawn or batch.branches)
            if not by:
                what = (
                    f"{names} left since the tests"
                    if withdrawn
                    else f"would land {names} at {batch.head[:9]}"
                )
                return Outcome(ExitCode.REFUSED, f"dry run: {what}; pass a name to act", batch)
            if withdrawn:
                if not self._claim([batch.lane], hold):
                    return Outcome(ExitCode.REFUSED, "the lane is busy; try again later", batch)
                batch = self._store.save(replace(without(batch, withdrawn), state=BatchState.ASSEMBLING))
                return Outcome(ExitCode.REFUSED, f"{names} left since the tests; run `assemble` again", batch)
            return self._land(self._store.save(replace(batch, approved_by=by)))

    def reject(self, number: int, reason: str, branches: Sequence[str] = ()) -> Outcome:
        """Close a batch. The named branches, or all, wait for a new commit; the others go back to the queue."""
        with ExitStack() as hold, self._store.train_lock():
            batch = self._store.get(number)
            if batch.state is BatchState.READY:
                # An approval may have died between the push and its record; Git says what is true.
                self._yard.settle()
                batch = self._store.get(number)
            if self._store.is_closed(number) or not (batch.is_open or batch.is_held):
                return Outcome(ExitCode.REFUSED, f"batch {number} is already {batch.state}", batch)
            if not self._claim([batch.lane], hold):
                return Outcome(
                    ExitCode.REFUSED, f"lane {batch.lane} is working on it; try again later", batch
                )
            batch = self._store.get(number)
            unknown = set(branches) - {item.id for item in batch.all_branches}
            if unknown:
                return Outcome(
                    ExitCode.REFUSED, f"not in batch {number}: {', '.join(sorted(unknown))}", batch
                )
            rejected = tuple(
                Ejection(item.id, item.commit, EjectionKind.REJECTED, reason)
                for item in batch.all_branches
                if not branches or item.id in branches
            )
            batch = replace(batch, ejections=(*batch.ejections, *rejected), reason=reason)
            return Outcome(ExitCode.DONE, "rejected", self._yard.close(batch, BatchState.REJECTED))

    def _claim(self, lanes: Sequence[int], hold: ExitStack) -> int | None:
        """Take the first lane nobody is working in, until `hold` closes."""
        return next((lane for lane in lanes if hold.enter_context(self._store.lane_lock(lane))), None)

    def _unfinished(self, target: str, lanes: Sequence[int], hold: ExitStack) -> Batch | None:
        for batch in self._store.live():
            if not batch.is_open or batch.lane not in lanes or not self._yard.needs_work(batch, target):
                continue
            with ExitStack() as trial:
                if not self._claim([batch.lane], trial):
                    continue
                # The process that had the lane may have finished the batch just before letting go.
                fresh = self._store.get(batch.number)
                if fresh.is_open and self._yard.needs_work(fresh, target):
                    hold.push(trial.pop_all())
                    return fresh
        return None

    def _next_batch(self, target: str, lanes: Sequence[int], hold: ExitStack) -> Batch | Outcome:
        free = [lane for lane in self._yard.free_lanes() if lane in lanes]
        planned = self._yard.plan(target).batches if free else ()
        lane = self._claim(free, hold) if planned else None
        if not planned or not lane:
            waiting = [item.number for item in self._store.live() if item.state is BatchState.READY]
            message = "nothing is ready to enter" if free and not planned else "no free lane"
            return Outcome(ExitCode.WAITING_FOR_APPROVAL if waiting else ExitCode.DONE, message)
        base, parent = self._yard.choose_base(target)
        return Batch(
            number=self._store.next_number(),
            track=planned[0].track,
            lane=lane,
            state=BatchState.ASSEMBLING,
            base=base,
            parent=parent,
            queued=tuple(to_branch(item) for item in planned[0].candidates),
        )

    def _start(self, batch: Batch, target: str) -> Batch:
        """Save the batch as in progress; when its base is gone or it was held, stack it again from scratch."""
        if batch.is_held or not self._yard.is_current(batch, target):
            base, parent = self._yard.choose_base(target, excluding=batch.number)
            batch = without(batch, self._yard.lost_dependencies(batch, target))
            batch = replace(
                batch,
                state=BatchState.ASSEMBLING,
                base=base,
                parent=parent,
                branches=(),
                queued=tuple(replace(item, stacked_commit="") for item in batch.all_branches),
                unions=(),
                tested_commit="",
                approved_by="",
                failures=(),
                unisolated=(),
                unstable_rounds=0,
                runs=0,
                restacks=batch.restacks + 1,
            )
        return self._store.save(replace(batch, reason="", infrastructure_error=""))

    def _work(self, batch: Batch) -> Outcome:
        try:
            batch = BatchRun(self._tools, batch).bring_to_ready()
        except AdapterError as error:
            stored = replace(self._store.get(batch.number), infrastructure_error=str(error))
            return Outcome(ExitCode.MACHINE_FAILED, str(error), self._store.save(stored))
        if batch.state is BatchState.READY:
            return Outcome(ExitCode.DONE, "ready for approval", batch)
        return Outcome(ExitCode.REFUSED, batch.reason, batch)

    def _approval_problem(self, batch: Batch, target: str) -> str:
        if batch.state is not BatchState.READY:
            return f"batch {batch.number} is {batch.state}, not ready"
        if batch.tested_commit != batch.head:
            return "the tests do not belong to this commit; run `assemble`"
        if not self._yard.is_current(batch, target):
            return f"{self._settings.target} moved after the tests; run `assemble`"
        return f"approve batch {batch.parent} first" if batch.base != target else ""

    def _withdrawn(self, batch: Batch) -> tuple[Ejection, ...]:
        """Return the branches that are not delivered any more, then the ones whose commits would bring them along."""
        delivered = {item.id: item.commit for item in self._candidates() if item.ready}
        members: tuple[Branch | Ejection, ...] = (*batch.branches, *self._yard.carried(batch))
        gone = tuple(
            Ejection(
                item.id, item.commit, EjectionKind.WITHDRAWN, "withdrawn or delivered again after the tests"
            )
            for item in members
            if delivered.get(item.id) != item.commit
        )
        left = {item.id for item in gone}
        carriers = (self._carrier(item, gone) for item in batch.branches if item.id not in left)
        return (*gone, *filter(None, carriers))

    def _carrier(self, branch: Branch, gone: Sequence[Ejection]) -> Ejection | None:
        carried = [item for item in gone if self._repository.is_ancestor(item.commit, branch.commit)]
        if not carried:
            return None
        names = ", ".join(item.id for item in carried)
        reason = f"contains {names}, withdrawn; leave it out, or deliver the same commit of it again"
        against = tuple((item.id, item.commit) for item in carried)
        return Ejection(branch.id, branch.commit, EjectionKind.CARRIER, reason, against=against)

    def _land(self, batch: Batch) -> Outcome:
        complaint = self._repository.push_target(batch.base, batch.head)
        # The remote is asked again: a push may succeed and still be reported as failed, and the reverse.
        if self._repository.is_ancestor(batch.head, self._repository.fetch_target()):
            return Outcome(ExitCode.DONE, "landed", self._yard.close(batch, BatchState.LANDED))
        return Outcome(ExitCode.REFUSED, f"the remote refused to advance: {complaint}", batch)
