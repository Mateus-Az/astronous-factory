"""Decides which delivered branches form the next batches, and why the others wait. Reads and runs nothing."""

import heapq
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field

from astronous.quality.merge_train.model import (
    Batch,
    BatchState,
    Candidate,
    Ejection,
    EjectionKind,
    LedgerEntry,
    Track,
)


@dataclass(frozen=True)
class Policy:
    sizes: Mapping[Track, int]
    standard_risks: Collection[str]
    isolated_areas: Collection[str]


@dataclass(frozen=True)
class Facts:
    candidates: tuple[Candidate, ...]
    live: tuple[Batch, ...]
    """Every batch that is open or held."""
    ledger: Mapping[str, LedgerEntry]
    base: str
    """Commit a new batch would be stacked on."""
    merged: Collection[str]
    """Commits already in the target."""
    missing: Collection[str]
    """Commits the repository does not have."""
    stacked: Mapping[str, int]
    """Commit to the open batch that contains it."""


@dataclass(frozen=True)
class PlannedBatch:
    track: Track
    candidates: tuple[Candidate, ...]


@dataclass(frozen=True)
class Waiting:
    id: str
    reason: str


@dataclass(frozen=True)
class Plan:
    base: str
    batches: tuple[PlannedBatch, ...]
    waiting: tuple[Waiting, ...]


@dataclass(frozen=True)
class _Pool:
    """Candidates free to travel, with the dependencies that the target does not have yet."""

    candidates: Mapping[str, Candidate]
    needs: Mapping[str, frozenset[str]]
    tracks: Mapping[str, Track]
    dependents: Mapping[str, list[str]] = field(default_factory=dict)


def commits_to_prove(candidates: Iterable[Candidate], ledger: Mapping[str, LedgerEntry]) -> dict[str, str]:
    """Return, per candidate and dependency, the commit that shows whether it is in the target."""
    candidates = tuple(candidates)
    landed = {
        name: ledger[name].landed_commit
        for item in candidates
        for name in item.depends_on
        if name in ledger and ledger[name].landed_commit
    }
    return landed | {item.id: item.commit for item in candidates}


def plan_batches(facts: Facts, policy: Policy) -> Plan:
    """Group ready candidates by track, urgent first and then oldest first.

    A branch enters only after its dependencies: in the target already, or earlier in the same batch.
    """
    reasons = _WaitingReasons(facts)
    ready = [item for item in facts.candidates if item.ready]
    waiting = [Waiting(item.id, reason) for item in ready if (reason := reasons.of(item))]
    held_back = {item.id for item in waiting}
    pool = _build_pool([item for item in ready if item.id not in held_back], facts, policy)
    batches: list[PlannedBatch] = []
    attempts = _failed_attempts(facts)
    for batch in _fill(pool, policy):
        branches = {(item.id, item.commit) for item in batch.candidates}
        holder = next((number for number, tried in attempts.items() if branches <= tried), None)
        if holder is None:
            batches.append(batch)
            continue
        reason = f"batch {holder} already failed with these branches on this base; repair the target or run `resume {holder}`"
        waiting += [Waiting(item.id, reason) for item in batch.candidates]
    placed = {item.id for batch in batches for item in batch.candidates} | {item.id for item in waiting}
    waiting += [
        Waiting(name, f"depends on {', '.join(sorted(needs))}, neither in the target nor in the same batch")
        for name, needs in pool.needs.items()
        if name not in placed
    ]
    busy = {batch.track for batch in facts.live if batch.is_open}
    batches.sort(key=lambda batch: _batch_priority(batch, busy))
    return Plan(facts.base, tuple(batches), tuple(sorted(waiting, key=lambda item: item.id)))


def _priority(candidate: Candidate) -> tuple[bool, float, str]:
    return not candidate.urgent, candidate.ready_since, candidate.id


def _batch_priority(batch: PlannedBatch, busy: Collection[Track]) -> tuple[object, ...]:
    """Urgent first; then a track with nothing in progress, so that no track waits behind the other."""
    has_urgent = any(item.urgent for item in batch.candidates)
    return not has_urgent, batch.track in busy, _priority(batch.candidates[0])


class _WaitingReasons:
    """Why one candidate cannot travel now, looked up without walking the batches again for each one."""

    def __init__(self, facts: Facts) -> None:
        self._facts = facts
        self._open = {
            branch.id: item.number for item in facts.live if item.is_open for branch in item.all_branches
        }
        self._delivered = {(item.id, item.commit) for item in facts.candidates if item.ready}
        self._live = {(branch.id, branch.commit) for item in facts.live for branch in item.all_branches}
        # A batch that failed without a culprit needs a person; a broken base only needs the target to move,
        # and one of the new branches may be the repair.
        self._held = {
            (branch.id, branch.commit): item.number
            for item in facts.live
            if item.state is BatchState.FAILED
            for branch in item.all_branches
        }
        self._ejections = {
            (item.id, item.commit): item for batch in facts.live for item in batch.ejections if item.is_final
        }

    def of(self, candidate: Candidate) -> str:
        facts, key = self._facts, (candidate.id, candidate.commit)
        if candidate.id in self._open:
            return f"in batch {self._open[candidate.id]}"
        if candidate.commit in facts.missing:
            return "the repository does not have this commit; fetch it"
        if candidate.commit in facts.merged:
            return "already in the target"
        if candidate.commit in facts.stacked:
            return f"already contained in batch {facts.stacked[candidate.commit]}"
        if key in self._held:
            number = self._held[key]
            return f"batch {number} failed without a culprit; run `reject {number}` or `resume {number}`"
        ejection = self._final_ejection(candidate)
        if ejection and self._still_stands(ejection):
            return f"left a batch ({ejection.kind}: {ejection.reason:.160}); waits for a new commit"
        return ""

    def _final_ejection(self, candidate: Candidate) -> Ejection | None:
        entry = self._facts.ledger.get(candidate.id)
        if entry and entry.ejection and entry.ejection.commit == candidate.commit:
            return entry.ejection
        return self._ejections.get((candidate.id, candidate.commit))

    def _still_stands(self, ejection: Ejection) -> bool:
        """A clash ends when the branches on the other side are gone; a carrier is free when what it carries is back."""
        if ejection.kind is EjectionKind.CARRIER:
            return not set(ejection.against) <= self._delivered
        return not ejection.against or all(self._is_around(*other) for other in ejection.against)

    def _is_around(self, branch: str, commit: str) -> bool:
        entry = self._facts.ledger.get(branch)
        landed = entry is not None and entry.landed_commit == commit
        return landed or (branch, commit) in self._live


def _build_pool(free: list[Candidate], facts: Facts, policy: Policy) -> _Pool:
    commits = commits_to_prove(facts.candidates, facts.ledger)
    needs = {
        item.id: frozenset(name for name in item.depends_on if commits.get(name) not in facts.merged)
        for item in free
    }
    dependents: dict[str, list[str]] = {}
    for name, required in needs.items():
        for dependency in required:
            dependents.setdefault(dependency, []).append(name)
    candidates = {item.id: item for item in free}
    return _Pool(candidates, needs, _tracks(candidates, dependents, policy), dependents)


def _tracks(
    candidates: Mapping[str, Candidate], dependents: Mapping[str, list[str]], policy: Policy
) -> dict[str, Track]:
    """Isolate risky candidates and, since they must travel together, everything that depends on them."""
    pending = [
        item.id
        for item in candidates.values()
        if item.risk not in policy.standard_risks or set(item.areas) & set(policy.isolated_areas)
    ]
    isolated: set[str] = set()
    while pending:
        name = pending.pop()
        if name not in isolated:
            isolated.add(name)
            pending += dependents.get(name, [])
    return {name: Track.ISOLATED if name in isolated else Track.STANDARD for name in candidates}


def _fill(pool: _Pool, policy: Policy) -> Iterable[PlannedBatch]:
    for track, size in policy.sizes.items():
        starters = [
            (_priority(item), name)
            for name, item in pool.candidates.items()
            if pool.tracks[name] is track and not pool.needs[name]
        ]
        heapq.heapify(starters)
        while starters:
            yield PlannedBatch(track, _take_batch(pool, starters, track, size))


def _take_batch(
    pool: _Pool, starters: list[tuple[tuple[bool, float, str], str]], track: Track, size: int
) -> tuple[Candidate, ...]:
    """Pop up to `size` candidates; one that depends on a chosen candidate competes as soon as it can."""
    chosen: dict[str, Candidate] = {}
    unlocked: list[tuple[tuple[bool, float, str], str]] = []
    while len(chosen) < size and (starters or unlocked):
        source = unlocked if unlocked and (not starters or unlocked[0] < starters[0]) else starters
        name = heapq.heappop(source)[1]
        chosen[name] = pool.candidates[name]
        for dependent in pool.dependents.get(name, ()):
            if pool.tracks[dependent] is track and pool.needs[dependent] <= chosen.keys():
                heapq.heappush(unlocked, (_priority(pool.candidates[dependent]), dependent))
    return tuple(chosen.values())


def _failed_attempts(facts: Facts) -> dict[int, set[tuple[str, str]]]:
    """Return the branches of each held batch that failed on the present base."""
    return {
        held.number: {(item.id, item.commit) for item in held.all_branches}
        for held in facts.live
        if held.is_held and held.base == facts.base
    }
