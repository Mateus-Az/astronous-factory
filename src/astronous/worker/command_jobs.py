"""Runs the declared steps on one commit and turns them into an answer: passed, failed, or no answer."""

import glob
import hashlib
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

from astronous.adapters import Assignment, Cause, Observation, Step, StepResult
from astronous.common.errors import AdapterError
from astronous.common.files import read_json, write_json
from astronous.knowledge.rulebook import change_since
from astronous.observability.output_digest import Request as DigestRequest
from astronous.observability.output_digest import digest
from astronous.worker.context import JobContext, run
from astronous.worker.copies import Place
from astronous.worker.early_check import RefusedError, look
from astronous.worker.evidence import Found, Request, collect
from astronous.worker.frames import judge_frames
from astronous.worker.isolation import Grants, read_enforced, sandboxed
from astronous.worker.model import Job, Outcome, answered, failed

_MAX_STEP_BYTES = 16 << 20
_MAX_FINDINGS = 20
_UNAVAILABLE = "unavailable"
_PRECHECK = "precheck.json"
_ASK_AGAIN_S = 10.0
"""Pause before a machine of a pool is asked again; a connection that dropped is often back by then."""
_AWAY_S = 300.0
"""How long nobody is sent to a machine of a pool that did not take its work twice."""
_REQUIRED_TESTS = "ASTRONOUS_REQUIRED_TESTS"
_MAX_WORDS = 3000
"""Characters of one broken step that travel in the reason; the coordinator keeps 4,000 of a reason."""


@dataclass(frozen=True)
class Check:
    """One run of all steps on one commit."""

    cause: Cause
    """`ok` passed, `exit` failed; anything else is no answer."""
    exit_code: int | None
    output: dict[str, Any] = field(default_factory=dict)
    found: Found = field(default_factory=Found)
    folder: Path = Path()
    """Where the steps ran: its `tree` has what they wrote."""
    is_away: bool = False
    """Whether the machine of the pool is why there is no answer."""

    @property
    def gave_answer(self) -> bool:
        return self.cause in (Cause.OK, Cause.EXIT)


def run_command(context: JobContext) -> Outcome:
    """Answer a `command` job: a gate, the tests or the evidence of one commit."""
    try:
        check = run_check(context, context.path, context.job.place.start_commit)
    except RefusedError as error:
        check = Check(Cause.EXIT, None, {"steps": [], "precheck": error.report, "reason": str(error)})
    if context.job.ran and check.cause is Cause.OK:
        check = _judge_by_ran_tests(context, check)
    if context.job.step == "gate" and check.cause is Cause.OK:
        check = _judge_by_owner_rules(context, check)
    if context.job.visual_check is not None and check.cause is Cause.OK:
        check = _judge_by_frames(context, context.job.visual_check, check)
    values: dict[str, Any] = {
        "exit_code": check.exit_code,
        "evidence": check.found.evidence,
        "files": check.found.files,
    }
    if check.gave_answer:
        return answered(check.cause, check.output, **values)
    return _blame_pool(check, Outcome(cause=check.cause, output=check.output, **values))


def _judge_by_owner_rules(context: JobContext, check: Check) -> Check:
    """Apply the rules of a person that block. A rule without an answer says nothing about the work."""
    base = context.job.place.expected_base
    context.repository.require([base])
    report = context.tools.owner.judge(context.job.project, change_since(context.path / "tree", base))
    output = {**check.output, "rules": asdict(report)}
    if report.outcome == "passed":
        return replace(check, output=output)
    if report.outcome == "blocked":
        reason = "\n".join(
            f"{one.path}:{one.line or ''} {one.problem} [{one.rule}] {one.text}"
            for one in report.findings[:_MAX_FINDINGS]
        )
        return replace(check, cause=Cause.EXIT, exit_code=1, output={**output, "reason": reason})
    reason = "; ".join(f"rule {rule} gave no answer: {why}" for rule, why in report.unanswered.items())
    return replace(check, cause=Cause.INVALID_OUTPUT, output={**output, "reason": reason})


def _judge_by_ran_tests(context: JobContext, check: Check) -> Check:
    """Fail steps that passed without running a test the change requires, as told by the file the gate declares."""
    required = check.output.get("precheck", {}).get("required_tests")
    if not required:
        return check
    # Found like evidence: inside the tree, and written by this run, never one that came with the commit.
    pattern = glob.escape(context.job.ran)
    report = collect(Request(check.folder / "tree", pattern, (), check.folder / "started")).files.values()
    ran = {line.strip() for path in report for line in path.read_text("utf-8", "replace").splitlines()}
    missing = [test for test in required if test not in ran]
    if not missing:
        return check
    reason = f"required tests did not run (not listed in {context.job.ran}): {', '.join(missing)}"
    return replace(check, cause=Cause.EXIT, exit_code=1, output={**check.output, "reason": reason})


def _judge_by_frames(context: JobContext, rules: Mapping[str, Any], check: Check) -> Check:
    """Add what `visual_check` measured to the evidence. A blocking defect fails it; a missing capture is no answer."""
    cause, reason, found = judge_frames(rules, check.folder, context.job.subject, check.found)
    if cause is Cause.OK:
        return replace(check, found=found)
    return replace(check, cause=cause, output={**check.output, "reason": reason}, found=found)


def run_check(context: JobContext, folder: Path, commit: str) -> Check:
    """Check `commit` inside `folder`; a machine of a pool that did not answer is asked once more.

    Its connection may have dropped after the work was done there, and elsewhere all of it would be repeated.
    """
    check = _run_steps(context, folder, commit)
    if not check.is_away:
        return check
    again = folder / "again"
    if not again.exists():
        context.stop.wait(_ASK_AGAIN_S)
        context.require_lease()
    return _run_steps(context, again, commit)


def _run_steps(context: JobContext, folder: Path, commit: str) -> Check:
    """Check out `commit` inside `folder`, run every step there and collect what it left."""
    job, tree = context.job, folder / "tree"
    if not job.steps:
        raise AdapterError("the job has no steps, so it would pass without checking anything")

    def prepare() -> Assignment:
        folder.mkdir(exist_ok=True)
        place = context.check_out(commit, tree)
        early = look(context, tree.resolve())
        write_json(folder / _PRECHECK, early)
        named = _pool_variables(job, commit)
        if required := early.get("required_tests"):
            named[_REQUIRED_TESTS] = "\n".join(required)
        place = replace(place, environment={**place.environment, **named})
        return Assignment(
            # Resolved, because a copy of the pool is behind a link.
            directory=tree.resolve(),
            environment=place.environment,
            steps=tuple(
                _guarded(context, _report(folder, number), place, step)
                for number, step in enumerate(job.steps)
            ),
            variants=job.variants,
            memory=int(job.uses.get("memory", 0)),
            wrap=context.settings.wrap,
        )

    seen = _blame_machine(run(context, folder, prepare), job.unavailable)
    found = collect(Request(tree, job.files, job.variants, folder / "started"))
    steps = [_describe(context, folder, step) for step in seen.steps]
    started = {step.name for step in seen.steps if step.status != "skipped"}
    reports = [_report(folder, number) for number, step in enumerate(job.steps) if step.name in started]
    enforced = read_enforced(context, seen, reports)
    output: dict[str, Any] = {"steps": steps, "missing": list(found.missing), "sandbox": enforced.report}
    early = read_json(folder / _PRECHECK)
    if early:
        output["precheck"] = early
    cause, reason = _judge(seen, found)
    if enforced.cause:
        cause, reason = enforced.cause, enforced.reason
    if reason:
        output["reason"] = "\n".join([reason, *_last_words(steps, cause)])
    is_unavailable = not enforced.cause and any(step.status == _UNAVAILABLE for step in seen.steps)
    is_away = bool(job.pool_machine) and is_unavailable and cause is Cause.LAUNCH
    return Check(cause, seen.exit_code, output, found, folder, is_away)


def _pool_variables(job: Job, commit: str) -> dict[str, str]:
    """Name the machine, and a run whose files there nobody else uses; asked again, the name is the same."""
    if not job.pool_machine:
        return {}
    # A digest, because the token proves whose result it is and must not reach another machine.
    run_name = hashlib.sha256(f"{job.token}/{commit}".encode()).hexdigest()[:16]
    return {"ASTRONOUS_POOL_MACHINE": job.pool_machine, "ASTRONOUS_POOL_RUN": run_name}


def _guarded(context: JobContext, report: Path, place: Place, step: Step) -> Step:
    """Put each step in a sandbox of its own, so that the runner outside writes results no step can change."""
    grants = Grants(
        read=(context.repository.path / "objects", *place.readable),
        write=place.writable,
        variables=tuple(place.environment),
    )
    return replace(step, command=(*sandboxed(context, "tester", report, grants), *step.command))


def _report(folder: Path, number: int) -> Path:
    return folder / f"sandbox-{number}.json"


def _blame_machine(seen: Observation, unavailable: tuple[int, ...]) -> Observation:
    """Mark the steps whose exit code says that their machine failed.

    The attempt gave no answer then, unless another step judged the code and said no.
    """
    steps = tuple(
        replace(step, status=_UNAVAILABLE)
        if step.status == "failed" and step.exit_code in unavailable
        else step
        for step in seen.steps
    )
    if steps == seen.steps:
        return seen
    has_judged = any(step.status == "failed" for step in steps)
    return replace(seen, steps=steps, cause=seen.cause if has_judged else Cause.LAUNCH)


def _judge(seen: Observation, found: Found) -> tuple[Cause, str]:
    if seen.cause is Cause.OK and found.missing:
        names = ", ".join(repr(variant) for variant in found.missing)
        return Cause.INVALID_OUTPUT, f"the steps passed but left no new evidence for variant {names}"
    if seen.cause is Cause.OK:
        return seen.cause, ""
    broken = [step for step in seen.steps if step.status in ("failed", "launch", _UNAVAILABLE)]
    names = ", ".join(f"{step.name} {step.variant}".strip() for step in broken)
    return seen.cause, f"{seen.cause.value}: {names or 'no step ended'}"


def _last_words(steps: list[dict[str, Any]], cause: Cause) -> list[str]:
    """Return what the broken steps printed. The next builder reads only the reason, so the name of a red test is here.

    What a broken machine printed is for a person, and only when that is why there is no answer.
    """
    told = "failed" if cause is Cause.EXIT else _UNAVAILABLE
    return [step["text"][-_MAX_WORDS:] for step in steps if step["status"] == told and step["text"]]


def _describe(context: JobContext, folder: Path, step: StepResult) -> dict[str, Any]:
    return {
        "name": step.name,
        "variant": step.variant,
        "status": step.status,
        "exit_code": step.exit_code,
        "duration_s": step.duration_s,
        "text": _text_of(context, folder, step) if step.status != "skipped" else "",
    }


def _text_of(context: JobContext, folder: Path, step: StepResult) -> str:
    """Shorten the output of one step and hide secrets in it, before it leaves this machine."""
    with (folder / "process" / "output").open("rb") as stream:
        # LIMIT: only the last 16 MB of a step are read; the whole text stays here until the job ends.
        stream.seek(max(step.start, step.end - _MAX_STEP_BYTES))
        raw = stream.read(step.end - stream.tell())
    request = DigestRequest(exit_code=step.exit_code, label=step.name, log_dir=folder / "logs")
    return context.tools.gate.mask_text(digest(raw, request, context.tools.digest).text).text


def failed_check(check: Check) -> Outcome:
    """Say that a check gave no answer, so the job that needed it has none either."""
    reason = str(check.output.get("reason", check.cause.value))
    return _blame_pool(check, failed(check.cause, reason, exit_code=check.exit_code))


def _blame_pool(check: Check, outcome: Outcome) -> Outcome:
    """Say that the machine of the pool is away, so that the work goes to the next one and no try is counted."""
    if not check.is_away:
        return outcome
    return replace(outcome, output={**outcome.output, "pool_machine_away": True}, not_before_s=_AWAY_S)
