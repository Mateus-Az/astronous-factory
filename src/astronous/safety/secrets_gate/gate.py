"""The gate: turns text and file names into a report, applying waivers. Pure; the caller reads the files."""

from collections.abc import Iterable, Sequence
from datetime import date

from astronous.safety.secrets_gate.detect import Detector
from astronous.safety.secrets_gate.model import Finding, MaskResult, Report, fingerprint
from astronous.safety.secrets_gate.names import SensitiveNames
from astronous.safety.secrets_gate.patch import AddedLine, TouchedFile, parse_patch
from astronous.safety.secrets_gate.settings import SENSITIVE_FILE_CATEGORY, Settings
from astronous.safety.secrets_gate.waivers import Waiver, apply_waivers

SENSITIVE_FILE_RULE = "sensitive-file"


class Gate:
    """One decision point for diffs, histories, logs and files, given settings, waivers and today's date."""

    def __init__(self, settings: Settings, waivers: Sequence[Waiver], today: date) -> None:
        self._settings = settings
        self._waivers = tuple(waivers)
        self._today = today
        self._code = Detector(settings, settings.min_literal_length)
        self._logs = Detector(settings, settings.min_literal_length_in_logs)
        self._names = SensitiveNames(settings.names)

    @property
    def settings(self) -> Settings:
        return self._settings

    def check_patch(self, text: str) -> Report:
        """Check what a diff adds: file names that were not deleted, and added lines."""
        patch = parse_patch(text)
        touched = [item for item in patch.touched if not item.deleted]
        return self._check_patch("diff", touched, patch.added)

    def check_history(self, text: str) -> Report:
        """Check every commit of a `git log -p` output, so a value added and later removed is still found."""
        patch = parse_patch(text)
        return self._check_patch("history", patch.touched, patch.added)

    def is_sensitive_name(self, path: str) -> bool:
        return self._names.is_sensitive(path)

    def scan_name(self, path: str, commit: str = "") -> list[Finding]:
        """Report a file that must never be versioned, judged by its name alone."""
        if not self._names.is_sensitive(path):
            return []
        basename = path.rsplit("/", 1)[-1]
        return [self._finding(path, 0, SENSITIVE_FILE_RULE, SENSITIVE_FILE_CATEGORY, basename, commit)]

    def scan_source_lines(self, path: str, lines: Iterable[str]) -> list[Finding]:
        """Report the matches of a file's lines."""
        found: list[Finding] = []
        for number, text in enumerate(lines, 1):
            found += self._scan(self._code, path, number, text, "")
        return found

    def scan_log_line(self, path: str, number: int, text: str) -> list[Finding]:
        """Report the matches of one log line; logs use the lower threshold for short credentials."""
        return self._scan(self._logs, path, number, text, "")

    def mask_line(self, text: str, extra_values: Sequence[str] = ()) -> MaskResult:
        """Mask one line as a log: matches become `[redacted:<rule>]`, extra values become `[redacted]`."""
        return self._logs.mask(text, _longest_first(extra_values))

    def mask_text(self, text: str, extra_values: Sequence[str] = ()) -> MaskResult:
        """Mask a text; a text without matches comes back identical, and masking twice changes nothing more."""
        ordered = _longest_first(extra_values)
        pieces: list[str] = []
        replacements = 0
        rules: set[str] = set()
        for line in text.splitlines(keepends=True):
            masked = self._logs.mask(line, ordered)
            pieces.append(masked.text)
            replacements += masked.replacements
            rules.update(masked.rules)
        return MaskResult("".join(pieces), replacements, tuple(sorted(rules)))

    def conclude(self, mode: str, findings: Iterable[Finding], files_checked: int) -> Report:
        """Apply the waivers and build the report."""
        blocking, waived = apply_waivers(findings, self._waivers, self._today)
        return Report(mode, tuple(blocking), tuple(waived), files_checked)

    def _check_patch(self, mode: str, touched: Sequence[TouchedFile], added: Sequence[AddedLine]) -> Report:
        findings: list[Finding] = []
        for commit, path in sorted({(item.commit, item.path) for item in touched}):
            findings += self.scan_name(path, commit)
        for line in added:
            findings += self._scan(self._code, line.path, line.number, line.text, line.commit)
        files = {item.path for item in touched} | {line.path for line in added}
        return self.conclude(mode, findings, len(files))

    def _scan(self, detector: Detector, path: str, number: int, text: str, commit: str) -> list[Finding]:
        return [
            self._finding(path, number, match.rule.name, match.rule.category, match.value, commit)
            for match in detector.find(text)
            if not match.rule.mask_only
        ]

    def _finding(self, path: str, line: int, rule: str, category: str, value: str, commit: str) -> Finding:
        return Finding(
            path=path,
            line=line,
            category=category,
            rule=rule,
            fingerprint=fingerprint(value),
            suggested_action=self._settings.actions[category],
            commit=commit,
        )


def _longest_first(values: Sequence[str]) -> tuple[str, ...]:
    return tuple(sorted({value for value in values if value}, key=len, reverse=True))
