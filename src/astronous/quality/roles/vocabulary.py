"""The fixed words of the role contracts. A project changes texts and limits, never this contract."""

from collections.abc import Mapping

VERDICTS: Mapping[str, tuple[str, ...]] = {
    "review": ("APPROVE", "CHANGES", "DOUBT"),
    "builder": ("READY", "BLOCKED"),
    "approver": ("APPROVE", "ESCALATE"),
    "plan": ("SPLIT", "WHOLE"),
}
EXIT_CODES: Mapping[str, int] = {
    "APPROVE": 0,
    "READY": 0,
    "SPLIT": 0,
    "WHOLE": 0,
    "CHANGES": 1,
    "ESCALATE": 1,
    "BLOCKED": 1,
    "DOUBT": 3,
}
INVALID_EXIT_CODE = 3

SECTIONS = ("CONTEXT", "CRITERIA", "DELIVERY", "DIFF", "OUT_OF_SCOPE", "IMAGES", "BATCH")
ACCESS_MODES = ("read", "write")
RISKS = ("low", "medium", "high")

SEVERITIES = ("high", "medium")
REACHES = ("default", "optional", "test")
ANCHOR_KINDS = ("reproduction", "criterion", "rule")
AXES = ("criterion", "standard", "test", "protocol", "visual")
OBSERVATION_KINDS = ("preexisting", "preference", "note")
BLOCKERS = ("access", "license", "spending", "deletion", "environment", "owned_file")
"""What may stop a builder: things outside its reach. Everything else it decides and records."""

MIN_SHA_LENGTH = 7
