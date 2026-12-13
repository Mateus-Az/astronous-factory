"""The live batches seen against the target: what each one stands on, when it is finished, what comes next."""

from collections.abc import Callable, Collection, Iterable, Sequence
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
        for number in self._store.half_closed():
            self._release(number)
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
        self._release(batch.number)
        return closed

    def _release(self, number: int) -> None:
        """Stop protecting the stack of a closed batch. The live file goes last, as the mark of work not done yet."""
        self._repository.release(number)
        self._store.forget_live(number)

    def _landed(self, batch: Batch, state: BatchState) -> Iterable[Branch | Ejection]:
        """A branch found in the target landed whatever the batch did; the others land with it."""
        merged = [item for item in batch.ejections if item.kind is EjectionKind.MERGED]
        return [*merged, *self.carried(batch), *batch.branches] if state is BatchState.LANDED else merged

    def carried(self, batch: Batch) -> Sequence[Ejection]:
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
        merged = self._merged(commits - missing, target)
        stacked = {
            commit: batch.number
            for batch in live
            if batch.is_open
            for commit in self._repository.between(target, batch.head)
        }
        base, _ = self.choose_base(target)
        facts = Facts(candidates, live, ledger, base, merged, missing, stacked)
        return plan_batches(facts, self._policy)

    def lost_dependencies(self, batch: Batch, target: str) -> tuple[Ejection, ...]:
        """Return the branches that need something the target no longer has: somebody may have taken it back."""
        inside = {item.id for item in batch.all_branches} | {item.id for item in self.carried(batch)}
        outside = {name for item in batch.all_branches for name in item.depends_on} - inside
        if not outside:
            return ()
        known = commits_to_prove(tuple(self._candidates()), self._store.ledger())
        commits = {known[name] for name in outside if name in known}
        merged = self._merged(commits - self._repository.missing(commits), target)
        lost = {name for name in outside if known.get(name) not in merged}
        return tuple(
            Ejection(
                item.id, item.commit, EjectionKind.DEPENDENCY, f"the target does not have {', '.join(gone)}"
            )
            for item in batch.all_branches
            if (gone := sorted(lost.intersection(item.depends_on)))
        )

    def _merged(self, commits: Collection[str], target: str) -> frozenset[str]:
        return frozenset(commits) - self._repository.outside(commits, of=target)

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
