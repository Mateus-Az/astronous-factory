"""Values that cross module boundaries: findings, waived findings and the report. Holds no rule."""

import hashlib
from dataclasses import dataclass
from typing import Any


def fingerprint(value: str) -> str:
    """Return 12 hex characters that identify a value without revealing it."""
    return hashlib.sha256(value.encode("utf-8", "surrogateescape")).hexdigest()[:12]


@dataclass(frozen=True)
class Finding:
    """One place where a rule matched. It carries the fingerprint of the value, never the value."""

    path: str
    line: int
    category: str
    rule: str
    fingerprint: str
    suggested_action: str
    commit: str = ""
    waiver_expired: bool = False

    def to_dict(self) -> dict[str, Any]:
        record: dict[str, Any] = {
            "path": self.path,
            "line": self.line,
            "category": self.category,
            "rule": self.rule,
            "fingerprint": self.fingerprint,
            "waiver_expired": self.waiver_expired,
            "suggested_action": self.suggested_action,
        }
        if self.commit:
            record["commit"] = self.commit
        return record


@dataclass(frozen=True)
class Waived:
    """A finding that an active waiver covers."""

    path: str
    line: int
    rule: str
    waiver_id: str


@dataclass(frozen=True)
class Report:
    """Result of one scan. It passes when no finding is left after the waivers."""

    mode: str
    findings: tuple[Finding, ...]
    waived: tuple[Waived, ...]
    files_checked: int
    files_too_big: tuple[str, ...] = ()
    """Files over the size limit. Nothing was read from them, so a report that passes says nothing about them."""

    @property
    def passed(self) -> bool:
        return not self.findings

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "mode": self.mode,
            "summary": {
                "blocked": len(self.findings),
                "waived": len(self.waived),
                "files_checked": self.files_checked,
                "files_too_big": len(self.files_too_big),
            },
            "findings": [finding.to_dict() for finding in self.findings],
            "waived": [vars(item) for item in self.waived],
            "files_too_big": list(self.files_too_big),
        }


@dataclass(frozen=True)
class MaskResult:
    """Text with every match replaced by a marker, how many were replaced and by which rules."""

    text: str
    replacements: int
    rules: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {"text": self.text, "replacements": self.replacements, "rules": list(self.rules)}
