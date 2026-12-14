"""Quiet hours: is a moment inside a person's daily window of silence?"""

from astronous.observability.notices.model import QuietHours

_DAY_MINUTES = 1440


def is_quiet(quiet: QuietHours | None, now: float) -> bool:
    if quiet is None:
        return False
    minute = (int(now // 60) + quiet.utc_offset_minutes) % _DAY_MINUTES
    if quiet.start < quiet.end:
        return quiet.start <= minute < quiet.end
    return minute >= quiet.start or minute < quiet.end
