"""Runs one job from beginning to end and always leaves a result, whatever went wrong.

A new kind of job is one function and one line here. Who runs what, and what happens next, is decided elsewhere.
"""

import logging
from collections.abc import Callable, Mapping

from astronous.adapters import Cause
from astronous.common.errors import AstronousError
from astronous.worker.agent_jobs import run_agent
from astronous.worker.batch_jobs import assemble, isolate, merge
from astronous.worker.command_jobs import run_command
from astronous.worker.context import JobContext, StoppedError
from astronous.worker.model import Outcome, answered, failed
from astronous.worker.room import wait_for_room
from astronous.worker.supervise import AbandonedError

LOG = logging.getLogger(__name__)


def clean_up(context: JobContext) -> Outcome:
    """Remove the finished folders of the subject from this machine. Open jobs and other machines are not touched."""
    return answered(Cause.OK, {"removed": context.tools.folders.remove_of(context.job.subject)})


KINDS: Mapping[str, Callable[[JobContext], Outcome]] = {
    "agent": run_agent,
    "command": run_command,
    "assemble": assemble,
    "isolate": isolate,
    "merge": merge,
    "clean_up": clean_up,
}


def perform(context: JobContext) -> Outcome:
    """Return how the job ended.

    Raises:
        AbandonedError: The worker is closing and the job goes on without it.
    """
    work = KINDS.get(context.job.kind)
    if work is None:
        return failed(Cause.LAUNCH, f"this worker does not know the job kind {context.job.kind!r}; update it")
    try:
        return work(context)
    except AbandonedError:
        raise
    except StoppedError as error:
        return failed(Cause.STOPPED, str(error))
    except (AstronousError, OSError) as error:
        reason = f"this machine could not do its part: {error}"
        return failed(Cause.LAUNCH, reason, not_before_s=wait_for_room(error))
    except Exception as error:
        # A defect in the worker must end as a failed attempt; a thread that just dies would hold the job forever.
        LOG.exception("job %s failed inside the worker", context.job.key)
        return failed(Cause.CRASH, f"defect in the worker: {error!r}")
