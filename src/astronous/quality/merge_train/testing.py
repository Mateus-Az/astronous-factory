"""Takes a batch to `ready`: full run, repetition of failures, isolation of the culprit, full run again."""

from collections.abc import Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from astronous.common.clock import Clock
from astronous.quality.merge_train.bisection import Span, choose_cuts, narrow, whole_stack
from astronous.quality.merge_train.errors import InfrastructureError
from astronous.quality.merge_train.git import Repository
from astronous.quality.merge_train.model import Batch, BatchState, Ejection, EjectionKind, FlakyTest
from astronous.quality.merge_train.runner import Runner, RunRequest, RunResult, Scope, Status, run_checked
from astronous.quality.merge_train.settings import Settings
from astronous.quality.merge_train.stacking import Stacker, without
from astronous.quality.merge_train.store import Store

_MAX_REASON_CHARS = 400


@dataclass(frozen=True)
class Tools:
    """What a batch needs to be worked on, wired once by the train."""

    repository: Repository
    store: Store
    runner: Runner
    settings: Settings
    clock: Clock


class _HeldError(Exception):
    """Work stops and no branch is blamed."""

    def __init__(self, state: BatchState, reason: str, **changes: Any) -> None:
        super().__init__(reason)
        self.changes = {"state": state, "reason": reason, **changes}


class BatchRun:
    """One attempt to bring one batch to `ready`. The caller owns the batch's lane while it lasts."""

    def __init__(self, tools: Tools, batch: Batch) -> None:
        self._tools = tools
        self._settings = tools.settings
        self._stacker = Stacker(tools.repository, tools.store, tools.settings)
        self._batch = batch

    def bring_to_ready(self) -> Batch:
        """Work until the whole head passes in one run, or until nobody can be blamed for what fails.

        Returns:
            The saved batch: `ready`, `failed` or `base_broken`.

        Raises:
            InfrastructureError: A machine failed. The stored batch is intact, and a new attempt resumes it.
        """
        try:
            while self._batch.state is not BatchState.READY:
                self._stack()
                self._test()
        except _HeldError as held:
            self._save(**held.changes)
        return self._batch

    def _stack(self) -> None:
        with self._timed("stack"):
            self._batch = self._stacker.stack(self._batch)
        if not self._batch.branches:
            raise _HeldError(BatchState.FAILED, "no branch stayed in the batch")

    def _test(self) -> None:
        self._save(state=BatchState.TESTING, tested_commit="", failures=())
        with self._timed("test"):
            result = self._run_head(Scope.FULL)
        if not result.passed:
            self._save(state=BatchState.ISOLATING, failures=result.failures)
            with self._timed("isolate"):
                result = self._repeat(result)
                if not result.passed:
                    self._isolate(result)
                    return
        self._save(state=BatchState.READY, tested_commit=self._batch.head, failures=())

    def _repeat(self, result: RunResult) -> RunResult:
        """Run failed tests again. One that passes once is recorded as flaky and blames nobody."""
        if result.status is Status.BUILD_FAILED:
            return result
        for _ in range(self._settings.retries):
            again = self._run_head(Scope.TESTS, result.failures)
            if again.status is Status.BUILD_FAILED:
                raise InfrastructureError(
                    f"commit {self._batch.head[:9]} built once and then failed to build"
                )
            self._record_flaky(sorted(set(result.failures) - set(again.failures)))
            result = again
            if result.passed:
                break
        return result

    def _isolate(self, result: RunResult) -> None:
        """Find the first position of the stack that fails, prove it with one more run, and act on it."""
        span = whole_stack(len(self._batch.branches))
        with self._lanes() as lanes:
            while not span.is_narrowed:
                cuts = choose_cuts(span, min(len(lanes), self._runs_left(span)))
                results = self._run_cuts(lanes, cuts, result)
                span = narrow(span, {cut: not found.passed for cut, found in results.items()})
                found = results.get(span.failing, result)
                self._require_same_kind(span.failing, result, found)
                result = found
            # The position before it was already seen passing, so this run completes the proof.
            self._runs_left(span)
            proof = self._run_cuts(lanes, (span.failing,), result)[span.failing]
        if proof.status is not result.status:
            self._count_unstable_round(result)
        elif span.failing == 0:
            failing = ", ".join(proof.failures[:8]) or "it does not build"
            reason = f"the base fails without any branch: {failing}"
            raise _HeldError(BatchState.BASE_BROKEN, reason, failures=proof.failures)
        else:
            self._eject(span.failing, proof)

    def _require_same_kind(self, position: int, expected: RunResult, found: RunResult) -> None:
        """Hold the batch when the tests could not be asked: a later branch repairs this build, and nobody is proved guilty."""
        is_unbuildable = found.status is Status.BUILD_FAILED and expected.status is Status.TESTS_FAILED
        # The base is different: if it does not build, that alone is the answer.
        if is_unbuildable and position:
            name = self._batch.branches[position - 1].id
            reason = f"the stack does not build at {name}, so the failed tests cannot be traced to a branch"
            raise _HeldError(BatchState.FAILED, reason, unisolated=self._names())

    def _count_unstable_round(self, result: RunResult) -> None:
        self._record_flaky(result.failures or ("build",))
        self._save(unstable_rounds=self._batch.unstable_rounds + 1)
        if self._batch.unstable_rounds >= self._settings.max_unstable_rounds:
            raise _HeldError(
                BatchState.FAILED,
                f"{self._batch.unstable_rounds} rounds without a stable result; see `flaky`",
                unisolated=self._names(),
            )

    def _eject(self, position: int, proof: RunResult) -> None:
        batch, branch = self._batch, self._batch.branches[position - 1]
        unions = {item.file for item in batch.unions if item.branch == branch.id}
        is_build = proof.status is Status.BUILD_FAILED
        # A build that breaks in a file this train joined is a conflict the author must solve, not bad work.
        joined = tuple(sorted(name for name in unions if is_build and _mentions(proof.error_files, name)))
        what = ("does not build: " if is_build else "breaks ") + ", ".join(proof.failures)
        below = ", ".join(item.id for item in batch.branches[: position - 1])
        reason = what[:_MAX_REASON_CHARS] + (f" (on top of {below})" if below else "")
        if joined:
            reason = f"after both sides of {', '.join(joined)} were kept, it {reason}"
        kind = EjectionKind.CONFLICT if joined else EjectionKind.BROKEN
        ejection = Ejection(branch.id, branch.commit, kind, reason, joined or proof.error_files)
        self._batch = self._tools.store.save(without(batch, [ejection]))

    def _run_head(self, scope: Scope, tests: tuple[str, ...] = ()) -> RunResult:
        self._runs_left(whole_stack(len(self._batch.branches)))
        self._save(runs=self._batch.runs + 1)
        return self._run(self._batch.lane, self._batch.head, scope, tests)

    def _run_cuts(self, lanes: Sequence[int], cuts: Sequence[int], result: RunResult) -> dict[int, RunResult]:
        """Run several stack positions at once, one per lane, asking only for what is known to fail."""
        self._save(runs=self._batch.runs + len(cuts))
        commits = (self._batch.base, *(item.stacked_commit for item in self._batch.branches))
        scope = Scope.BUILD if result.status is Status.BUILD_FAILED else Scope.TESTS
        with ThreadPoolExecutor(len(cuts)) as pool:
            runs = {
                cut: pool.submit(
                    self._run, lane, commits[cut], scope, result.failures if scope is Scope.TESTS else ()
                )
                for lane, cut in zip(lanes, cuts, strict=False)
            }
            return {cut: run.result() for cut, run in runs.items()}

    def _run(self, lane: int, commit: str, scope: Scope, tests: tuple[str, ...]) -> RunResult:
        worktree = lane_worktree(self._settings.worktrees_dir, lane)
        self._tools.repository.check_out(worktree, commit)
        request = RunRequest(self._batch.number, lane, str(worktree), self._batch.base, commit, scope, tests)
        return run_checked(self._tools.runner, request, self._settings.known_failures)

    def _runs_left(self, span: Span) -> int:
        left = self._settings.max_runs - self._batch.runs
        if left > 0:
            return left
        suspects = self._names()[max(span.passing, 0) : span.failing]
        reason = f"{self._batch.runs} runs spent without closing the batch; nobody was blamed"
        raise _HeldError(BatchState.FAILED, reason, unisolated=suspects)

    @contextmanager
    def _lanes(self) -> Iterator[list[int]]:
        """Yield this batch's lane and every lane that no open batch uses, held for the block."""
        used = {batch.lane for batch in self._tools.store.live() if batch.is_open}
        with ExitStack() as held:
            spare = [
                lane
                for lane in range(1, self._settings.max_lanes + 1)
                if lane not in used and held.enter_context(self._tools.store.lane_lock(lane))
            ]
            yield [self._batch.lane, *spare]

    @contextmanager
    def _timed(self, phase: str) -> Iterator[None]:
        started = self._tools.clock()
        yield
        spent = self._batch.seconds.get(phase, 0.0) + max(0.0, self._tools.clock() - started)
        self._save(seconds={**self._batch.seconds, phase: round(spent, 1)})

    def _record_flaky(self, tests: Sequence[str]) -> None:
        if tests:
            found = tuple(FlakyTest(test, self._batch.head) for test in tests)
            self._save(flaky=(*self._batch.flaky, *found))

    def _names(self) -> tuple[str, ...]:
        return tuple(item.id for item in self._batch.branches)

    def _save(self, **changes: Any) -> None:
        self._batch = self._tools.store.save(replace(self._batch, **changes))


def lane_worktree(worktrees_dir: Path, lane: int) -> Path:
    return worktrees_dir / f"merge-train-lane-{lane}"


def _mentions(error_files: Sequence[str], name: str) -> bool:
    """Compilers print absolute paths, Git relative ones."""
    written = [file.replace("\\", "/") for file in error_files]
    return any(file == name or file.endswith(f"/{name}") for file in written)
