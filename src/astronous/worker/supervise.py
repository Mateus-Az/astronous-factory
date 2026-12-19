"""Watches one piece of work until it ends, and ends it when it is told to, is silent or takes too long."""

import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace

from astronous.adapters import Adapter, Cause, Handle, Observation, WindowReading
from astronous.common.clock import Clock
from astronous.common.errors import AstronousError
from astronous.common.processes import close_wake, create_wake, signal_wake

POLL_S = 2.0


class AbandonedError(AstronousError):
    """The worker is closing. The work goes on alone, and the next worker attaches to it."""


class StopSignal:
    """Asks a job to end, from another thread. The first request wins."""

    def __init__(self) -> None:
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._abandoned = False
        self.reason = ""
        self.descriptor = create_wake()
        """Signaled once a request came, so a wait for a process ends at once."""

    def request(self, reason: str) -> None:
        if not self._event.is_set():
            self.reason = reason
            self._announce()

    def abandon(self) -> None:
        """Stop watching without touching the process."""
        if not self._event.is_set():
            self._abandoned = True
            self._announce()

    def close(self) -> None:
        """Release the handle. Only the thread that runs the job calls it, as its last step."""
        with self._lock:
            if self.descriptor >= 0:
                close_wake(self.descriptor)
                self.descriptor = -1

    def _announce(self) -> None:
        with self._lock:
            self._event.set()
            if self.descriptor >= 0:
                signal_wake(self.descriptor)

    def is_set(self) -> bool:
        """Tell whether the work must end now.

        Raises:
            AbandonedError: The worker is closing.
        """
        if self._abandoned:
            raise AbandonedError("the worker is closing")
        return self._event.is_set()

    def wait(self, seconds: float) -> bool:
        self._event.wait(seconds)
        return self.is_set()


@dataclass(frozen=True)
class Limits:
    deadline: float
    """On the clock given to `supervise`, so that a worker restart does not give more time."""
    silence_s: float | None
    memory_is_limited: bool
    first_output_s: float | None = None
    """Applies only while nothing at all was written."""


@dataclass(frozen=True)
class Watch:
    """What `supervise` needs besides the work itself."""

    limits: Limits
    stop: StopSignal
    clock: Clock
    poll_s: float = POLL_S
    on_session: Callable[[str], None] = lambda session: None
    """Called once the agent names its session, so that it can be resumed even after a crash."""
    on_quota: Callable[[Mapping[str, WindowReading]], None] = lambda readings: None
    """Called when the agent says something new about the quota of its account."""


def supervise(adapter: Adapter, handle: Handle, watch: Watch) -> Observation:
    """Return how the work ended. The whole process group is gone when this returns.

    Raises:
        AbandonedError: The worker is closing; the work was left running.
    """
    began = watch.clock()
    progress, session = _Progress(began, began, -1), ""
    quota: Mapping[str, WindowReading] = {}
    while True:
        seen = adapter.observe(handle)
        if seen.session != session:
            session = seen.session
            watch.on_session(session)
        if seen.quota != quota:
            quota = seen.quota
            watch.on_quota(quota)
        if not seen.running:
            return _explained(seen, watch.limits)
        now = watch.clock()
        if seen.activity != progress.activity:
            progress = replace(progress, changed=now, activity=seen.activity)
        end = _reason_to_end(watch, now, progress)
        if end:
            adapter.stop(handle)
            return _ended_by_worker(adapter.observe(handle), end)
        handle.process.wait(min(watch.poll_s, watch.limits.deadline - now), watch.stop.descriptor)


@dataclass(frozen=True)
class _Progress:
    # LIMIT: a worker that attaches again counts from then; keep the start of the process when that matters.
    began: float
    changed: float
    activity: int


@dataclass(frozen=True)
class _End:
    cause: Cause
    reason: str = ""


def _reason_to_end(watch: Watch, now: float, progress: _Progress) -> _End | None:
    if watch.stop.is_set():
        return _End(Cause.STOPPED)
    if now >= watch.limits.deadline:
        return _End(Cause.TIMEOUT)
    first_s = watch.limits.first_output_s
    if first_s is not None and progress.activity == 0 and now - progress.began >= first_s:
        return _End(Cause.SILENCE, f"the agent never wrote anything in {first_s:g} s after it started")
    silence_s = watch.limits.silence_s
    if silence_s is not None and now - progress.changed >= silence_s:
        return _End(Cause.SILENCE)
    return None


def _ended_by_worker(seen: Observation, end: _End) -> Observation:
    # A program that waits for its quota looks silent; the limit it declared is the real cause.
    if seen.pause and end.cause is not Cause.STOPPED:
        return replace(seen, cause=seen.pause.cause)
    return replace(seen, cause=end.cause, reason=end.reason)


def _explained(seen: Observation, limits: Limits) -> Observation:
    # LIMIT: any SIGKILL that the worker did not send reads as memory when the machine limits it; a prefix that
    # reports its own reason would tell them apart.
    if seen.was_killed and limits.memory_is_limited and seen.cause in (Cause.CRASH, Cause.EXIT):
        return replace(seen, cause=Cause.MEMORY)
    return seen
