"""The gate: turns text and file names into a report, applying waivers. Pure; the caller reads the files."""

from collections.abc import Iterable, Iterator, Sequence
from datetime import date

from astronous.safety.secrets_gate.detect import Detector, Masker, Place
from astronous.safety.secrets_gate.model import Finding, MaskResult, Report, fingerprint
from astronous.safety.secrets_gate.names import SensitiveNames
from astronous.safety.secrets_gate.patch import PatchReader, TouchedFile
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
        return self.check_patch_lines(text.split("\n"))

    def check_patch_lines(self, lines: Iterable[str]) -> Report:
        """Like `check_patch`, for a diff read line by line, without line ends."""
        reader = PatchReader()
        findings = self._scan_patch(reader, lines)
        return self._conclude_patch("diff", [item for item in reader.touched if not item.deleted], findings)

    def check_history(self, text: str) -> Report:
        """Check every commit of a `git log -p` output, so a value added and later removed is still found."""
        return self.check_history_lines(text.split("\n"))

    def check_history_lines(self, lines: Iterable[str]) -> Report:
        """Like `check_history`, for a log read line by line, without line ends."""
        reader = PatchReader()
        findings = self._scan_patch(reader, lines)
        return self._conclude_patch("history", reader.touched, findings)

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
        return self._scan(self._code, _numbered(path, lines))

    def scan_log_lines(self, path: str, lines: Iterable[str]) -> list[Finding]:
        """Report the matches of a log's lines; logs use the lower threshold for short credentials."""
        return self._scan(self._logs, _numbered(path, lines))

    def masker(self, extra_values: Sequence[str] = ()) -> Masker:
        """Return a masker for the lines of one log: matches become `[redacted:<rule>]`, extra values `[redacted]`."""
        return Masker(self._logs, _longest_first(extra_values))

    def mask_text(self, text: str, extra_values: Sequence[str] = ()) -> MaskResult:
        """Mask a text; a text without matches comes back identical, and masking twice changes nothing more."""
        masker = self.masker(extra_values)
        pieces: list[str] = []
        replacements = 0
        rules: set[str] = set()
        for line in text.splitlines(keepends=True):
            masked = masker.mask(line)
            pieces.append(masked.text)
            replacements += masked.replacements
            rules.update(masked.rules)
        return MaskResult("".join(pieces), replacements, tuple(sorted(rules)))

    def conclude(
        self, mode: str, findings: Iterable[Finding], files_checked: int, files_too_big: Sequence[str] = ()
    ) -> Report:
        """Apply the waivers and build the report."""
        blocking, waived = apply_waivers(findings, self._waivers, self._today)
        return Report(mode, tuple(blocking), tuple(waived), files_checked, tuple(files_too_big))

    def _scan_patch(self, reader: PatchReader, lines: Iterable[str]) -> list[Finding]:
        added = ((Place(line.commit, line.path, line.number), line.text) for line in reader.read(lines))
        return self._scan(self._code, added)

    def _conclude_patch(self, mode: str, touched: Sequence[TouchedFile], findings: list[Finding]) -> Report:
        names: list[Finding] = []
        for commit, path in sorted({(item.commit, item.path) for item in touched}):
            names += self.scan_name(path, commit)
        return self.conclude(mode, names + findings, len({item.path for item in touched}))

    def _scan(self, detector: Detector, lines: Iterable[tuple[Place, str]]) -> list[Finding]:
        return [
            self._finding(
                place.path, place.number, match.rule.name, match.rule.category, match.value, place.commit
            )
            for place, match in detector.scan(lines)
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


def _numbered(path: str, lines: Iterable[str]) -> Iterator[tuple[Place, str]]:
    return ((Place("", path, number), text) for number, text in enumerate(lines, 1))


def _longest_first(values: Sequence[str]) -> tuple[str, ...]:
    return tuple(sorted({value for value in values if value}, key=len, reverse=True))
