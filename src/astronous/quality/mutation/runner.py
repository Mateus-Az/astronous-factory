"""Runs the check: list the mutations, prove the tests pass untouched, break one line at a time, restore.

Decides nothing about the exit code (see `cli`) and writes no report file.
"""

import hashlib
import os
import signal
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from astronous.common import files
from astronous.quality.mutation import journal
from astronous.quality.mutation.candidates import (
    is_production_path,
    language_for,
    parse_added_lines,
    select_mutations,
)
from astronous.quality.mutation.config import MutationConfig
from astronous.quality.mutation.errors import MutationError
from astronous.quality.mutation.operators import Mutation, replace_line
from astronous.quality.mutation.process import expand_command, git, run_command
from astronous.quality.mutation.report import (
    COMPILE_ERROR,
    KILLED,
    LISTED,
    SURVIVED,
    TIMED_OUT,
    MutationResult,
    Report,
)
from astronous.quality.programs import STOP_SIGNALS

Clock = Callable[[], float]
_SLOW_RUN_FACTOR = 3
_PLAIN_DIFF = ("--no-color", "--no-ext-diff", "--no-textconv", "--src-prefix=a/", "--dst-prefix=b/")


@dataclass(frozen=True)
class _Budget:
    """Time left to spend; `baseline_s` is how long the unmodified tests took."""

    deadline: float
    baseline_s: float


def run(
    config: MutationConfig, environ: Mapping[str, str] = os.environ, clock: Clock = time.monotonic
) -> Report:
    """Run the whole check on the worktree and return the report. Mutated files are always restored.

    Runs on one worktree take turns: a second run waits, so it never mistakes a live run's mutation for a dead one's.
    """
    with files.exclusive_lock(journal.lock_path(config.state_dir, config.worktree)):
        return _run_locked(config, environ, _forward_only(clock))


def _forward_only(clock: Clock) -> Clock:
    """A clock that starts at 0 and never goes back: a step back of the system clock cannot stretch the budget."""
    previous: float | None = None
    elapsed = 0.0

    def read() -> float:
        nonlocal previous, elapsed
        now = clock()
        if previous is not None and now > previous:
            elapsed += now - previous
        previous = now
        return elapsed

    return read


def _run_locked(config: MutationConfig, environ: Mapping[str, str], clock: Clock) -> Report:
    started = clock()
    restored = journal.recover(config.state_dir, config.worktree)

    def finish(verdict: str, reason: str, items: Sequence[MutationResult] = ()) -> Report:
        return Report(verdict, reason, tuple(items), round(clock() - started, 2), restored)

    try:
        mutations = discover(config)
    except MutationError as error:
        return finish("error", str(error))
    if not mutations:
        return finish("skipped", "no_mutable_line")
    if config.list_only or not config.command:
        return finish("skipped", "list_only", [_result(m, LISTED, None) for m in mutations])
    mutations, heavy = _drop_compiled_for_heavy_targets(config, mutations)
    if not mutations:
        return finish("skipped", f"heavy_target: {', '.join(heavy)}")
    outcome = _mutate_all(config, mutations, environ, clock, started + config.time_limit_s)
    if outcome is None:
        return finish("skipped", "baseline_failed")
    items, reason = outcome
    if not items:
        return finish("skipped", reason or "nothing_tested")
    survived = any(item.status == SURVIVED for item in items)
    return finish("warning" if survived else "passed", reason, items)


def discover(config: MutationConfig) -> list[Mutation]:
    """Return the mutations of the lines added since `base_ref`. Reads Git and files, writes nothing.

    Raises:
        MutationError: Git could not produce the diff.
    """
    try:
        git(config.worktree, "rev-parse", "--is-inside-work-tree")
    except MutationError as error:
        raise MutationError(
            f"{config.worktree} is not a git worktree; pass a git repository with --worktree <path>"
        ) from error
    diff = git(config.worktree, "diff", "-U0", *_PLAIN_DIFF, f"{config.base_ref}...HEAD")
    added = parse_added_lines(diff, lambda path: is_production_path(path, config))
    return select_mutations(added, lambda path: _read_source(config.worktree, path), config)


def run_id(config: MutationConfig) -> str:
    """Return the configured id, or a short digest of HEAD so each commit has its own report."""
    if config.run_id:
        return config.run_id
    try:
        return hashlib.sha1(git(config.worktree, "rev-parse", "HEAD").encode()).hexdigest()[:10]
    except MutationError:
        return "error"


def _read_source(worktree: Path, path: str) -> str | None:
    file = worktree / path
    if file.is_symlink() or worktree.resolve() not in file.resolve().parents:
        return None
    try:
        return file.read_bytes().decode("utf-8", "surrogateescape")
    except OSError:
        return None


def _heavy_targets(config: MutationConfig) -> list[str]:
    pattern = config.heavy_target_pattern
    return [
        target.name
        for target in config.targets
        if (pattern and pattern.search(target.name))
        or (target.sources is not None and target.sources > config.max_target_sources)
    ]


def _drop_compiled_for_heavy_targets(
    config: MutationConfig, mutations: list[Mutation]
) -> tuple[list[Mutation], list[str]]:
    """A heavy target makes every compiled-language mutation too expensive; interpreted ones stay."""
    heavy = _heavy_targets(config)
    if not heavy:
        return mutations, heavy
    kept = [m for m in mutations if not _is_compiled(config, m.path)]
    return kept, heavy


def _is_compiled(config: MutationConfig, path: str) -> bool:
    rule = language_for(path, config.languages)
    return rule is not None and rule.compiled


def _mutate_all(
    config: MutationConfig,
    mutations: list[Mutation],
    environ: Mapping[str, str],
    clock: Clock,
    deadline: float,
) -> tuple[list[MutationResult], str] | None:
    with tempfile.TemporaryDirectory(prefix="mutation-pyc-", ignore_cleanup_errors=True) as cache:
        env = {**environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPYCACHEPREFIX": cache}
        base_limit = config.base_time_limit_s or config.time_limit_s / 2
        baseline_s = 0.0
        for argv in dict.fromkeys(tuple(expand_command(config.command, m.path)) for m in mutations):
            started = clock()
            if run_command(list(argv), config.worktree, env, base_limit).returncode != 0:
                return None
            baseline_s = max(baseline_s, clock() - started)
        budget = _Budget(deadline, baseline_s)
        with _stop_as_exit():
            return _run_each(config, mutations, env, clock, budget)


def _run_each(
    config: MutationConfig,
    mutations: list[Mutation],
    env: Mapping[str, str],
    clock: Clock,
    budget: _Budget,
) -> tuple[list[MutationResult], str]:
    results: list[MutationResult] = []
    for mutation in mutations:
        left = budget.deadline - clock()
        if left <= 0:
            return results, "partial_budget"
        allowed = min(left, max(config.min_run_timeout_s, _SLOW_RUN_FACTOR * budget.baseline_s))
        results.append(_try_mutation(config, mutation, env, allowed))
    return results, ""


def _try_mutation(
    config: MutationConfig, mutation: Mutation, env: Mapping[str, str], timeout_s: float
) -> MutationResult:
    target = config.worktree / mutation.path
    original = target.read_bytes()
    argv = expand_command(config.command, mutation.path)
    journal.record(
        config.state_dir, config.worktree, mutation.path, original
    )  # before any write to the source
    try:
        target.write_bytes(replace_line(original, mutation))
        outcome = run_command(argv, config.worktree, env, timeout_s)
    finally:
        target.write_bytes(original)
        journal.clear(config.state_dir, config.worktree)
    return _result(
        mutation,
        _classify(config, mutation.path, outcome.returncode, outcome.output_tail),
        outcome.returncode,
    )


def _classify(config: MutationConfig, path: str, returncode: int | None, output: str) -> str:
    if returncode is None:
        return TIMED_OUT
    if returncode == 0:
        return SURVIVED
    rule = language_for(path, config.languages)
    if rule and rule.compile_error_pattern and rule.compile_error_pattern.search(output):
        return COMPILE_ERROR
    return KILLED


def _result(mutation: Mutation, status: str, returncode: int | None) -> MutationResult:
    return MutationResult(
        mutation.path, mutation.line, mutation.operator, mutation.before, mutation.after, status, returncode
    )


@contextmanager
def _stop_as_exit() -> Iterator[None]:
    """Turn a request to stop into an exit so the `finally` that restores the file runs."""
    if threading.current_thread() is not threading.main_thread():
        yield  # Only the main thread can take a signal handler; a run in a worker thread keeps the default.
        return
    previous = {number: signal.signal(number, lambda *_: sys.exit(143)) for number in STOP_SIGNALS}
    try:
        yield
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)
