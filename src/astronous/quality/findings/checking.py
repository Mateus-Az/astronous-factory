"""Confirms a finding: runs its command again or reads its quote again, on the change and on the base."""

from collections.abc import Callable, Collection, Sequence
from dataclasses import asdict, dataclass, field

from astronous.common.errors import AdapterError
from astronous.quality.findings.advice import CONFIRM, Adviser, Question, other_provider, read_answer
from astronous.quality.findings.model import (
    APPROVE,
    CONFIRMED,
    DOUBT,
    INCONCLUSIVE,
    PREEXISTING,
    REFUSED,
    REJECTED,
    REPEATED,
    Assessment,
    Change,
    Finding,
)
from astronous.quality.findings.proof import REPRODUCTION, RULE, Proof, contains, digest, read_proof
from astronous.quality.findings.settings import Settings
from astronous.quality.findings.tree import FORBIDDEN, PASSED, UNKNOWN, Run, Tree


@dataclass
class Checker:
    """Assesses the proofs of one round. A command shared by several findings runs once."""

    request: str
    requirement: str
    change: Change
    change_tree: Tree
    base_tree: Tree
    settings: Settings
    closed: Collection[str]
    """Evidence already answered in an earlier round."""
    adviser: Adviser | None
    monotonic: Callable[[], float]
    _runs: dict[tuple[str, tuple[str, ...]], Run] = field(default_factory=dict)
    _deadline: float = 0.0

    def __post_init__(self) -> None:
        self._deadline = self.monotonic() + self.settings.total_timeout_s

    def assess(self, finding: Finding) -> Assessment:
        proof = read_proof(finding)
        if proof.kind == REPRODUCTION:
            return self._assess_command(finding, proof)
        return self._assess_quote(finding, proof)

    def _assess_command(self, finding: Finding, proof: Proof) -> Assessment:
        run = self._run("change", self.change_tree, proof.argv)
        evidence = digest(proof.argv, run.result, run.trace)
        if run.result == FORBIDDEN:
            return Assessment(REFUSED, f"the command may not run: {run.trace}", evidence)
        if run.result == UNKNOWN:
            return Assessment(INCONCLUSIVE, f"the command gave no answer: {run.trace}", evidence)
        if run.result == PASSED:
            return Assessment(REJECTED, "the command passes on this commit", evidence)
        if not self._is_new(finding) and self._run("base", self.base_tree, proof.argv) == run:
            return Assessment(PREEXISTING, "the command fails the same way on the base", evidence)
        if evidence in self.closed:
            return Assessment(REPEATED, "answered in an earlier round, with the same evidence", evidence)
        return Assessment(CONFIRMED, f"the command fails: {_last_line(run.trace)}", evidence)

    def _assess_quote(self, finding: Finding, proof: Proof) -> Assessment:
        text = self.change_tree.read(finding.file)
        place, problem = _flagged_text(text, finding, is_changed=finding.file in self.change.files)
        is_genuine = self._is_genuine(proof)
        evidence = digest(proof.kind, proof.file, proof.quote, finding.file, place, is_genuine)
        if problem or not is_genuine:
            return Assessment(REJECTED, problem or self._missing_quote(proof), evidence)
        if proof.kind == RULE and not self._is_new(finding) and not self._is_in_change(finding):
            return Assessment(
                PREEXISTING, f"{finding.file}:{finding.line} is not part of the change", evidence
            )
        if evidence in self.closed:
            return Assessment(REPEATED, "answered in an earlier round, with the same evidence", evidence)
        if finding.blocking and self.adviser and self.settings.confirm_quotes and self.settings.advisers:
            return self._ask(self.adviser, finding, evidence)
        return Assessment(CONFIRMED, "the quote and the place were read again", evidence)

    def _ask(self, adviser: Adviser, finding: Finding, evidence: str) -> Assessment:
        names = self.settings.advisers
        provider = other_provider(names, {finding.provider}) or next(iter(names))
        subject = asdict(finding) | {"commit": self.change.commit, "base": self.change.base}
        try:
            answer = read_answer(
                adviser.ask(Question(CONFIRM, provider, finding.reviewer, self.request, subject))
            )
        except AdapterError as error:
            return Assessment(INCONCLUSIVE, f"nobody confirmed it: {error}", evidence)
        status = {APPROVE: REJECTED, DOUBT: INCONCLUSIVE}.get(answer.verdict, CONFIRMED)
        return Assessment(status, answer.reason, evidence, provider)

    def _run(self, side: str, tree: Tree, argv: tuple[str, ...]) -> Run:
        if (side, argv) not in self._runs:
            in_time = self.monotonic() < self._deadline
            self._runs[side, argv] = tree.run(argv) if in_time else Run(UNKNOWN, "the round ran out of time")
        return self._runs[side, argv]

    def _is_new(self, finding: Finding) -> bool:
        """Tell whether the age of the problem does not matter: promised by the request, or made reachable by it."""
        path, _, line = finding.reached_from.rpartition(":")
        is_reached = line.isdecimal() and int(line) > 0 and self.change.touches(path, int(line))
        return finding.owed_by_change or is_reached

    def _is_in_change(self, finding: Finding) -> bool:
        return self.change.touches(finding.file, finding.line, self.settings.near_lines)

    def _is_genuine(self, proof: Proof) -> bool:
        if proof.kind == RULE:
            # The base counts too: a change must not escape a rule by deleting it.
            texts: Sequence[str | None] = (self.base_tree.read(proof.file), self.change_tree.read(proof.file))
        else:
            texts = (self.requirement,)
        return any(text and contains(text, proof.quote, self.settings.min_quote_chars) for text in texts)

    def _missing_quote(self, proof: Proof) -> str:
        return f"{proof.file or 'the requirement'} does not contain the quoted text"


def _flagged_text(text: str | None, finding: Finding, *, is_changed: bool) -> tuple[str, str]:
    """Return the text the finding points at, and what is wrong with the place, if anything."""
    if text is None:
        return "", "" if is_changed else f"{finding.file} is not in this commit"
    if finding.line == 0:
        return text, ""
    lines = text.split("\n")
    if finding.line > len(lines):
        return "", f"{finding.file} has {len(lines)} lines, not {finding.line}"
    return lines[finding.line - 1].strip(), ""


def _last_line(trace: str) -> str:
    return trace.rstrip().rpartition("\n")[2][:200]
