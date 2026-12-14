"""The result of a check: counts derived from the items, never stored twice."""

from dataclasses import dataclass
from typing import Any

LISTED = "listed"
KILLED = "killed"
SURVIVED = "survived"
TIMED_OUT = "timed_out"
COMPILE_ERROR = "compile_error"


@dataclass(frozen=True)
class MutationResult:
    path: str
    line: int
    operator: str
    before: str
    after: str
    status: str
    returncode: int | None


@dataclass(frozen=True)
class Report:
    """`verdict` is `passed`, `warning` (a mutation survived), `skipped` or `error`; `reason` says why."""

    verdict: str
    reason: str
    items: tuple[MutationResult, ...]
    duration_s: float
    restored: int = 0

    def count(self, status: str) -> int:
        return sum(item.status == status for item in self.items)

    @property
    def tested(self) -> int:
        return sum(item.status != LISTED for item in self.items)

    @property
    def detection_rate_pct(self) -> float:
        """Share of valid mutations the tests noticed; a timeout counts as noticed, a build error does not count."""
        valid = self.tested - self.count(COMPILE_ERROR)
        if valid == 0:
            return 100.0
        return round(100 * (self.count(KILLED) + self.count(TIMED_OUT)) / valid, 1)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "verdict": self.verdict,
            "reason": self.reason,
            "tested": self.tested,
            "killed": self.count(KILLED),
            "survived": self.count(SURVIVED),
            "timed_out": self.count(TIMED_OUT),
            "compile_errors": self.count(COMPILE_ERROR),
            "detection_rate_pct": self.detection_rate_pct,
            "duration_s": self.duration_s,
            "items": [vars(item) for item in self.items],
        }
        if self.restored:
            data["restored"] = self.restored
        return data

    def to_markdown(self) -> str:
        """Return a short summary that names every surviving mutation."""
        head = f"# mutation: {self.verdict} {self.reason}".rstrip()
        counts = (
            f"{self.tested} tested, {self.count(KILLED)} killed, {self.count(SURVIVED)} survived, "
            f"{self.count(TIMED_OUT)} timed out, {self.count(COMPILE_ERROR)} did not compile; "
            f"detection {self.detection_rate_pct}%"
        )
        survivors = [
            f"- SURVIVED {item.path}:{item.line} {item.operator}: `{item.before}` -> `{item.after}`"
            for item in self.items
            if item.status == SURVIVED
        ]
        return "\n".join([head, counts, *survivors]) + "\n"
