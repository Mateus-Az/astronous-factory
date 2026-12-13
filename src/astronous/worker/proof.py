"""Checks what a reviewer claims before its verdict counts. Off unless `settle_reviews` of `findings` is on."""

from pathlib import Path
from typing import Any

from astronous.quality.findings import Review, Reviewed
from astronous.quality.findings.local import CheckOut
from astronous.quality.findings.repository import export
from astronous.worker.context import JobContext
from astronous.worker.isolation import Grants, sandboxed


def settle_review(context: JobContext, raw: str, verdict: dict[str, Any]) -> dict[str, Any]:
    """Return the verdict that the proofs support; only confirmed findings reach the next builder.

    Raises:
        AstronousError: The repository, the ledger or the answer cannot be read.
    """
    settler, job = context.tools.settler, context.job
    if not settler.settings.settle_reviews or not job.place.expected_base:
        return verdict
    given = job.input
    texts = (given.get(name) for name in ("title", "text", "done_when"))
    reviewed = Reviewed(
        # LIMIT: each role is settled alone, and each machine keeps its own ledger, so two roles that report one
        # problem are not joined; settle the whole round in one job when that costs real work.
        request=f"{job.subject}/{job.role}",
        repository=context.repository.path,
        base=job.place.expected_base,
        commit=job.place.start_commit,
        risk=str(given.get("risk") or "medium"),
        requirement="\n".join(str(text) for text in texts if text),
        reviews=(Review(job.role, job.provider or "unknown", raw),),
    )
    settled = settler.settle(reviewed, _wrap(context), _check_out(context))
    reasons = settled["reasons"] if settled["verdict"] == "DOUBT" else []
    return {
        **verdict,
        "verdict": settled["verdict"],
        "findings": [*reasons, *settled["for_builder"]],
        "settled": {name: settled[name] for name in ("reasons", "items")},
    }


def _wrap(context: JobContext) -> tuple[str, ...]:
    report = context.path / "sandbox-proof.json"
    return (*context.settings.wrap, *sandboxed(context, "tester", report, Grants()))


def _check_out(context: JobContext) -> CheckOut:
    if not context.tools.copies.shares(context.job.project):
        return export

    def from_pool(_repository: Path, commit: str, folder: Path) -> None:
        context.check_out(commit, folder)

    return from_pool
