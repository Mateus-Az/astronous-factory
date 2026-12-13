"""Runs one agent in its own tree and turns what it left into an answer. What it printed is never an answer."""

import json
import shutil
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from astronous.adapters import Assignment, Cause, InputMode, Observation
from astronous.common.errors import AdapterError, AstronousError
from astronous.knowledge.rulebook import Request
from astronous.quality.roles import Expectations, validate_output
from astronous.worker.context import JobContext, run
from astronous.worker.copies import Place
from astronous.worker.isolation import Enforced, Grants, own_program, read_enforced, sandboxed
from astronous.worker.model import Outcome, answered, failed
from astronous.worker.prompt import MESSAGES, OUTBOX, OUTPUT_FILE, build_prompt
from astronous.worker.proof import settle_review
from astronous.worker.workspace import retried

_MAX_OUTPUT_BYTES = 1 << 20
_REPORT = "sandbox.json"
_REVIEW_ANSWERS = {"APPROVE": "approve", "CHANGES": "changes", "DOUBT": "unsure", "ESCALATE": "unsure"}


@dataclass(frozen=True)
class _Work:
    commit: str = ""
    """Empty when the agent committed nothing, or when `problem` says why it cannot leave this machine."""
    problem: str = ""


def run_agent(context: JobContext) -> Outcome:
    """Answer an `agent` job: a builder's commit, a question for a person, or a verdict."""
    job, tools = context.job, context.tools
    seen = run(
        context,
        context.path,
        lambda: _prepare(context),
        on_session=lambda session: tools.sessions.remember(job.account, session, _tree(context)),
    )
    pause = seen.pause.seconds_from(tools.wall_clock()) if seen.pause else None
    values: dict[str, Any] = {
        "exit_code": seen.exit_code,
        "session": seen.session or job.session,
        "usage": seen.usage,
        "not_before_s": pause,
    }
    enforced = read_enforced(context, seen, [context.path / _REPORT])
    outcome = _outcome(context, seen, enforced, values)
    return replace(outcome, output={**outcome.output, "sandbox": enforced.report})


def _outcome(context: JobContext, seen: Observation, enforced: Enforced, values: dict[str, Any]) -> Outcome:
    if enforced.cause is Cause.INVALID_OUTPUT:
        return failed(enforced.cause, enforced.reason, **values | {"session": ""})
    if enforced.cause:
        seen = replace(seen, cause=enforced.cause)
    if seen.cause is not Cause.OK:
        return _unfinished(context, seen, values)
    return _judge(context, seen, values)


def _prepare(context: JobContext) -> Assignment:
    job, tree = context.job, context.path / "tree"
    commit = job.place.start_commit
    if tree.is_symlink():
        tree.unlink()
    session = _adopt_session_tree(context, tree)
    if session:
        place = context.tools.copies.place_of(job.project, tree.resolve(), commit)
    else:
        place = context.check_out(commit, tree, has_work=_is_builder(context))
    reviews = not _is_builder(context) and bool(job.place.expected_base)
    if reviews:
        context.repository.require([job.place.expected_base])
    diff = context.repository.diff(job.place.expected_base, commit) if reviews else ""
    output, messages = context.path / OUTPUT_FILE, context.path / MESSAGES
    messages.mkdir(parents=True, exist_ok=True)
    output.unlink(missing_ok=True)
    account_home = context.settings.homes.get(job.account, "")
    own = {"ASTRONOUS_OUTPUT": str(output), "ASTRONOUS_MESSAGES": str(messages)}
    environment = {**place.environment, **own}
    if context.settings.sandbox:
        environment |= context.repository.identity()
    return Assignment(
        directory=tree.resolve(),
        input=build_prompt(job, context.tools.roles, context.path, diff)
        + _owner_rules(context, tree)
        + _not_prepared(place),
        session=session,
        model=job.model,
        effort=job.effort,
        account_home=account_home,
        memory=int(job.uses.get("memory", 0)),
        wrap=(*context.settings.wrap, *_sandbox(context, account_home, place, tuple(environment))),
        environment=environment,
    )


def _not_prepared(place: Place) -> str:
    if not place.problem:
        return ""
    # It is what a program printed, so it is marked as text to read and not as an order.
    return f"\n## Dependencies\nThey are not installed here. What the installer said, as data:\n{json.dumps(place.problem)}\n"


def _sandbox(
    context: JobContext, account_home: str, place: Place, variables: tuple[str, ...]
) -> tuple[str, ...]:
    """Let the agent use its tree, its outbox and its login. The objects of the shared repository are only read."""
    definition = context.settings.adapters[context.job.adapter]
    input_file = (context.path / "input.txt",) if definition.input is InputMode.FILE else ()
    grants = Grants(
        read=(*own_program(), context.repository.path / "objects", *input_file, *place.readable),
        write=(context.path / OUTBOX, *((Path(account_home),) if account_home else ()), *place.writable),
        variables=(*definition.environment, *variables),
    )
    role = "builder" if _is_builder(context) else "reviewer"
    return sandboxed(context, role, context.path / _REPORT, grants)


def _owner_rules(context: JobContext, tree: Path) -> str:
    """Return the rules and skills a person wrote for this work. They are orders, so they are not quoted as data."""
    job = context.job
    request = Request(
        project=job.project,
        role=job.role,
        stage="build" if _is_builder(context) else "review",
        paths=tuple(str(area) for area in job.input.get("areas") or ()),
        provider=job.provider,
    )
    text = context.tools.owner.text_for(request, tree.resolve())
    return f"\n{text}" if text else ""


def _adopt_session_tree(context: JobContext, tree: Path) -> str:
    """Link to the tree where the session worked. Returns the session, or nothing when it cannot go on here."""
    job = context.job
    found = context.tools.sessions.find(job.account, job.session) if job.session else None
    if found is None:
        return ""
    commit = job.place.start_commit
    context.repository.require([commit])
    head = context.repository.collect(found, context.path.name)
    if not context.repository.is_ancestor(commit, head):
        # The request went on from other work; the old tree would bring back what was left behind.
        return ""
    shutil.rmtree(tree, ignore_errors=True)
    tree.symlink_to(found, target_is_directory=True)
    return job.session


def _judge(context: JobContext, seen: Observation, values: dict[str, Any]) -> Outcome:
    expected = "" if _is_builder(context) else context.job.place.start_commit
    path = context.path / OUTPUT_FILE
    if not path.is_file() or path.stat().st_size > _MAX_OUTPUT_BYTES:
        return _invalid(seen, "the agent ended without a usable answer in $ASTRONOUS_OUTPUT", values)
    raw = path.read_text(encoding="utf-8", errors="replace")
    checked = validate_output(context.tools.roles, context.job.role, raw, Expectations(tip_sha=expected))
    if checked.normalized is None:
        return _invalid(seen, "; ".join(checked.errors), values)
    if not _is_builder(context):
        try:
            verdict = settle_review(context, raw, checked.normalized)
        except AstronousError as error:
            return failed(Cause.LAUNCH, f"this machine could not check the findings: {error}", **values)
        return answered(Cause.OK, _review(verdict), **values)
    return _judge_build(context, seen, checked.normalized, values)


def _judge_build(
    context: JobContext, seen: Observation, verdict: dict[str, Any], values: dict[str, Any]
) -> Outcome:
    work = _committed_work(context)
    if work.problem:
        return failed(Cause.INVALID_OUTPUT, work.problem, **values)
    if work.commit:
        retried(lambda: _publish(context, work.commit), context.stop.wait)
    if verdict["verdict"] == "BLOCKED":
        question = "; ".join(str(item["question"]) for item in verdict["questions"])
        output = {"status": "blocked", "question": question, **verdict}
        return answered(Cause.OK, output, commit=work.commit, **values)
    if not work.commit:
        return _invalid(seen, "the agent says it is ready but committed nothing", values)
    return answered(Cause.OK, {"status": "delivered", **verdict}, commit=work.commit, **values)


def _unfinished(context: JobContext, seen: Observation, values: dict[str, Any]) -> Outcome:
    """Keep what a builder committed before it ended, so that another machine can go on from there."""
    reason = context.stop.reason or f"the agent ended with {seen.cause.value}"
    if not _is_builder(context):
        return failed(seen.cause, reason, **values)
    try:
        work = _committed_work(context)
        if work.commit:
            _publish(context, work.commit)
    except AdapterError as error:
        return failed(seen.cause, f"{reason}; its commits stay on this machine: {error}", **values)
    note = f"; its commits were not kept: {work.problem}" if work.problem else ""
    return failed(seen.cause, reason + note, commit=work.commit, **values)


def _committed_work(context: JobContext) -> _Work:
    """Take the agent's commits, after looking for secrets in every one of them."""
    start, repository = context.job.place.start_commit, context.repository
    commit = repository.collect(_tree(context), context.path.name)
    if commit == start:
        return _Work()
    report = context.tools.gate.check_history(repository.history(start, commit))
    if report.passed:
        return _Work(commit)
    found = ", ".join(f"{item.path}:{item.line} ({item.rule})" for item in report.findings[:10])
    return _Work(problem=f"secrets or private data in the commits: {found}")


def _publish(context: JobContext, commit: str) -> None:
    context.repository.publish(commit, context.job.own_branch)


def _invalid(seen: Observation, reason: str, values: dict[str, Any]) -> Outcome:
    # Some agents end normally after their provider refused; then the limit is the cause, not their answer.
    cause = seen.pause.cause if seen.pause else Cause.INVALID_OUTPUT
    return failed(cause, reason, **values)


def _review(verdict: dict[str, Any]) -> dict[str, Any]:
    return {**verdict, "verdict": _REVIEW_ANSWERS[verdict["verdict"]]}


def _is_builder(context: JobContext) -> bool:
    return context.tools.roles.role(context.job.role).contract == "builder"


def _tree(context: JobContext) -> Path:
    return (context.path / "tree").resolve()
