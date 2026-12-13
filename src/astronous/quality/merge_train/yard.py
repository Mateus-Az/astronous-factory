"""The live batches seen against the target: what each one stands on, when it is finished, what comes next."""

from collections.abc import Callable, Iterable, Sequence
from dataclasses import replace

from astronous.quality.merge_train.errors import MergeTrainError
from astronous.quality.merge_train.git import Repository
from astronous.quality.merge_train.model import (
    Batch,
    BatchState,
    Branch,
    Candidate,
    Ejection,
    EjectionKind,
    LedgerEntry,
    Track,
)
from astronous.quality.merge_train.planner import Facts, Plan, Policy, commits_to_prove, plan_batches
from astronous.quality.merge_train.settings import Settings
from astronous.quality.merge_train.store import Store


class Yard:
    """Changes batches only in `settle` and `close`; the caller holds the train lock for both."""

    def __init__(
        self,
        settings: Settings,
        store: Store,
        repository: Repository,
        candidates: Callable[[], Sequence[Candidate]],
    ) -> None:
        self._settings = settings
        self._store = store
        self._repository = repository
        self._candidates = candidates
        sizes = {Track.STANDARD: settings.max_standard_batch, Track.ISOLATED: settings.max_isolated_batch}
        self._policy = Policy(sizes, settings.standard_risks, settings.isolated_areas)

    def settle(self) -> str:
        """Fetch the target and close every batch that landed, by any route, or that has nothing left to try."""
        target = self._repository.fetch_target()
        for batch in self._store.live():
            if batch.state is BatchState.READY and self._repository.is_ancestor(batch.head, target):
                self.close(batch, BatchState.LANDED)
        for batch in self._store.live():
            if batch.is_held and not (batch.all_branches and self.is_current(batch, target)):
                self.close(batch, batch.state)
        return target

    def close(self, batch: Batch, state: BatchState) -> Batch:
        ledger = self._store.ledger()
        outcomes = {
            item.id: replace(ledger.get(item.id, LedgerEntry()), ejection=item, ejected_in=batch.number)
            for item in batch.ejections
            if item.is_final and ledger.get(item.id, LedgerEntry()).ejected_in <= batch.number
        }
        for item in self._landed(batch, state):
            outcomes[item.id] = replace(ledger.get(item.id, LedgerEntry()), landed_commit=item.commit)
        closed = self._store.close(replace(batch, state=state), outcomes)
        self._repository.release(batch.number)
        return closed

    def _landed(self, batch: Batch, state: BatchState) -> Iterable[Branch | Ejection]:
        """A branch found in the target landed whatever the batch did; the others land with it."""
        merged = [item for item in batch.ejections if item.kind is EjectionKind.MERGED]
        return [*merged, *self._carried(batch), *batch.branches] if state is BatchState.LANDED else merged

    def _carried(self, batch: Batch) -> Iterable[Ejection]:
        """Return the contained branches still inside the stack: the branch that carried one may have left."""
        contained = [item for item in batch.ejections if item.kind is EjectionKind.CONTAINED]
        missing = self._repository.missing([item.commit for item in contained]) if contained else ()
        return [
            item
            for item in contained
            if item.commit not in missing and self._repository.is_ancestor(item.commit, batch.head)
        ]

    def plan(self, target: str) -> Plan:
        candidates, ledger, live = tuple(self._candidates()), self._store.ledger(), self._store.live()
        commits = set(commits_to_prove(candidates, ledger).values())
        missing = self._repository.missing(commits)
        merged = commits - missing - self._repository.outside(commits - missing, of=target)
        stacked = {
            commit: batch.number
            for batch in live
            if batch.is_open
            for commit in self._repository.between(target, batch.head)
        }
        base, _ = self.choose_base(target)
        facts = Facts(candidates, live, ledger, base, frozenset(merged), missing, stacked)
        return plan_batches(facts, self._policy)

    def choose_base(self, target: str, excluding: int = 0) -> tuple[str, int | None]:
        """Stack on a batch that awaits approval, one level only, or else on the target."""
        for batch in self._store.live():
            if batch.state is BatchState.READY and batch.base == target and batch.number != excluding:
                return batch.head, batch.number
        return target, None

    def is_current(self, batch: Batch, target: str) -> bool:
        if batch.base == target:
            return True
        if batch.parent is None:
            return False
        parent = self._store.get(batch.parent)
        return parent.state is BatchState.READY and (parent.base, parent.head) == (target, batch.base)

    def needs_work(self, batch: Batch, target: str) -> bool:
        if batch.state is BatchState.READY:
            return not self.is_current(batch, target)
        return batch.is_open or batch.is_held

    def free_lanes(self) -> list[int]:
        used = {batch.lane for batch in self._store.live() if batch.is_open}
        return [lane for lane in range(1, self._settings.max_lanes + 1) if lane not in used]

    def require_not_travelling(self, batch: Batch) -> None:
        mine = {item.id for item in batch.all_branches}
        for other in self._store.live():
            shared = mine & {item.id for item in other.all_branches}
            if other.is_open and other.number != batch.number and shared:
                raise MergeTrainError(f"{', '.join(sorted(shared))} already in batch {other.number}")
