"""The two questions other code may ask: run a campaign, and compare what is stored."""

import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any

from astronous.quality.evaluation.campaign import Campaign, Outcome, Planned, Progress, plan, run_campaign
from astronous.quality.evaluation.comparison import Comparison, Rules, compare, pair_runs
from astronous.quality.evaluation.judge import Agreement, measure, read_labels
from astronous.quality.evaluation.model import RunResult
from astronous.quality.evaluation.settings import Settings
from astronous.quality.evaluation.store import Store
from astronous.quality.evaluation.trees import digest
from astronous.quality.evaluation.trial import Bench


@dataclass(frozen=True)
class Answer:
    campaign: Campaign
    comparison: Comparison
    agreement: Agreement | None
    outcome: Outcome | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "campaign": self.campaign.name,
            "baseline": self.campaign.baseline.fingerprint,
            "candidate": self.campaign.candidate.fingerprint,
            "comparison": self.comparison.to_dict(),
            "judge": asdict(self.agreement) if self.agreement else None,
            "outcome": asdict(self.outcome) if self.outcome else None,
        }


def run(settings: Settings, report: Progress, monotonic: Callable[[], float] = time.monotonic) -> Answer:
    """Run what is missing, then compare. Finished runs are never repeated."""
    store = Store(settings.state_folder)
    bench = Bench(
        work_folder=store.work_folder,
        instructions=settings.instructions,
        ignored_names=settings.ignored_names,
        run_cost_limit=settings.run_cost_limit,
        monotonic=monotonic,
        judge=settings.judge,
    )
    with store.writing():
        outcome = run_campaign(settings.campaign, store, bench, report)
    return compare_stored(settings, outcome)


def compare_stored(settings: Settings, outcome: Outcome | None = None) -> Answer:
    """Compare the stored runs of the campaign, and count this look when it has new data."""
    store = Store(settings.state_folder)
    identity = settings.judge.identity if settings.judge else ""
    planned = list(plan(settings.campaign, identity))
    baseline = _load(store, planned, settings.campaign.baseline.fingerprint)
    candidate = _load(store, planned, settings.campaign.candidate.fingerprint)
    pairs = pair_runs(baseline, candidate)
    agreement = _agreement(settings, [*baseline, *candidate])
    rules = Rules(
        error_rate=settings.error_rate,
        smallest_difference=settings.smallest_difference,
        look=_look(store, settings.campaign, [run.run_id for pair in pairs for run in pair]),
        count_judge=bool(agreement and agreement.trusted),
    )
    return Answer(settings.campaign, compare(pairs, len(settings.campaign.cases), rules), agreement, outcome)


def _load(store: Store, planned: list[Planned], fingerprint: str) -> list[RunResult]:
    found = (store.load(item.run_id) for item in planned if item.configuration.fingerprint == fingerprint)
    return [result for result in found if result]


def _agreement(settings: Settings, results: list[RunResult]) -> Agreement | None:
    if not settings.judge or not any(case.needs_judge for case in settings.campaign.cases):
        return None
    labels = read_labels(settings.labels_path)
    return measure(results, labels, settings.minimum_labels, settings.minimum_kappa)


def _look(store: Store, campaign: Campaign, run_ids: list[str]) -> int:
    if not run_ids:
        return 1
    sides = (campaign.baseline.fingerprint, campaign.candidate.fingerprint)
    cases = sorted(case.fingerprint for case in campaign.cases)
    return store.look(digest(*sides, *cases), digest(*sorted(run_ids)))
