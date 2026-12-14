"""Turns the coordinator's answers into text for a person. Pure; a missing key shows as `-`, never as an error."""

import shlex
import time
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

Json = Mapping[str, Any]
_UNITS = ((86_400, "d"), (3_600, "h"), (60, "m"), (1, "s"))


def age(seconds: float) -> str:
    """Write a length of time with its two largest units, such as `2h 5m`."""
    rest, parts = max(int(seconds), 0), []
    for size, unit in _UNITS:
        count, rest = divmod(rest, size)
        if count:
            parts.append(f"{count}{unit}")
    return " ".join(parts[:2]) or "0s"


def overview(status: Json, now: float) -> str:
    now = status.get("now") or now
    agents = _mapping(status, "agents")
    requests = _mapping(status, "requests")
    lines = [
        f"agents    {_show(agents, 'used')} of {_show(agents, 'limit')}",
        f"requests  {', '.join(f'{count} {stage}' for stage, count in requests.items()) or 'none'}",
        f"questions {_show(status, 'questions')}",
    ]
    oldest = _mapping(status, "oldest_wait")
    if oldest:
        waited = _since(oldest, "since", now)
        lines.append(
            f"oldest    {_show(oldest, 'id')}, {waited} in {_show(oldest, 'stage')}: {_show(oldest, 'reason')}"
        )
    machines = [
        (_show(item, "id"), _show(item, "state"), _since(item, "seen_at", now), _show(item, "reason"))
        for item in _items(status, "machines")
    ]
    accounts = [
        (_show(item, "id"), _show(item, "state"), _show(item, "reason"), _quota(item, now))
        for item in _items(status, "accounts")
    ]
    pool_machines = [
        (_show(item, "id"), f"{_show(item, 'used')} of {_show(item, 'slots')}", _skipped(item, now))
        for item in _items(status, "pool_machines")
    ]
    in_use = [item for item in _items(status, "pools") if item.get("used")]
    pools = [tuple(_show(item, key) for key in ("name", "used", "limit")) for item in in_use]
    for header, rows in (
        (("machine", "state", "seen", "why no work"), machines),
        (("pool machine", "slots in use", "why skipped"), pool_machines),
        (("account", "state", "reason", "quota"), accounts),
        (("in use", "now", "limit"), pools),
    ):
        lines += ["", table(header, rows)] if rows else []
    return "\n".join(lines)


def _skipped(machine: Json, now: float) -> str:
    until = machine.get("away_until")
    again = f" (asked again in {age(until - now)})" if until else ""
    return f"{_show(machine, 'reason')}{again}"


def _quota(account: Json, now: float) -> str:
    """Show every window with its ceiling and the age of its reading, such as `week 47% of 85% (4m ago)`."""
    windows = [
        f"{_show(item, 'window')} {item.get('used_percent'):g}% of {item.get('ceiling_percent'):g}% "
        f"({_since(item, 'read_at', now)} ago{_pace(item, now)})"
        for item in _items(account, "quota")
    ]
    return ", ".join(windows) or "no quota reading"


def _pace(item: Json, now: float) -> str:
    """Write the pace of one window, such as `; 32.4%/day, 6.5%/day lasts, ends in 23h`; nothing without one."""
    pace, lasting, ends_at = (
        item.get(key) for key in ("pace_percent_per_day", "allowed_percent_per_day", "ends_at")
    )
    if pace is None:
        return ""
    text = f"; {pace:g}%/day"
    if lasting is not None:
        text += f", {lasting:g}%/day lasts"
    return f"{text}, ends in {age(ends_at - now)}" if ends_at else text


def request_list(page: Json, now: float) -> str:
    rows = [
        (
            _show(item, "id"),
            _show(item, "stage"),
            _since(item, "since", now),
            _show(item, "project"),
            _show(item, "title"),
        )
        for item in _items(page, "items")
    ]
    text = table(("request", "stage", "for", "project", "title"), rows) if rows else "no request matches"
    return f"{text}\nthere are more; narrow the list with --project and --stage" if page.get("next") else text


def request(found: Json, now: float) -> str:
    lines = [
        f"{_show(found, 'id')}  {_show(found, 'title')}",
        f"stage    {_show(found, 'stage')}, for {_since(found, 'since', now)}",
        f"project  {_show(found, 'project')}",
        f"reason   {_show(found, 'reason')}",
    ]
    lines += [f"note     {_show(note, 'by')}: {_show(note, 'text')}" for note in _items(found, "notes")]
    columns = ("kind", "status", "cause", "machine", "account", "sandbox")
    jobs = [tuple(_show(job, key) for key in columns) for job in _items(found, "jobs")]
    return "\n".join([*lines, *(["", table(columns, jobs)] if jobs else [])])


def decisions(found: Json) -> str:
    """List the decisions about one request and its batches, in the order they came, each with the facts it read."""
    lines = []
    own, shared = _items(found, "items"), _items(found, "batches")
    for item in sorted([*own, *shared], key=lambda item: item.get("at") or 0):
        outcome = f" [{item['outcome']}]" if item.get("outcome") else ""
        batch = f"{_show(item, 'subject')}  " if item in shared else ""
        lines.append(
            f"{_moment(item.get('at'))}  {_show(item, 'rule')}  {batch}{_show(item, 'action')}{outcome}"
        )
        lines.append(f"    because {_show(item, 'reason')}")
        facts = item.get("facts")
        if facts:
            lines.append(f"    facts: {_join(facts)}")
    if held := found.get("held"):
        lines.append(f"now {held}")
    return "\n".join(lines) or "nothing was decided about it yet"


def replay(found: Json) -> str:
    """Say whether every recorded decision still follows from its facts, and name the ones that do not."""
    items = _items(found, "items")
    lines = [
        f"{_moment(item.get('at'))}  {_show(item, 'subject')}  {', '.join(item['rules'])}  DECIDES DIFFERENTLY NOW"
        for item in items
        if not item.get("same")
    ]
    return "\n".join([*lines, f"{len(items) - len(lines)} of {len(items)} decisions come out the same"])


def questions(found: Json, now: float) -> str:
    """List the open questions, each with the command that answers it for exactly what was shown."""
    blocks = []
    for item in _items(found, "items"):
        identity, options = _show(item, "id"), [str(option) for option in item.get("options") or ()]
        basis = shlex.quote(str(item.get("basis") or ""))
        blocks.append(
            f"{identity}  {_show(item, 'purpose')} for {_show(item, 'subject')}, asked {_since(item, 'asked_at', now)} ago\n"
            f"    {_show(item, 'text')}\n"
            f"    astronous answer {shlex.quote(identity)} {'|'.join(options) or 'ANSWER'} --basis={basis}"
        )
    return "\n".join(blocks) or "nobody is waiting for an answer"


def sizes(parts: Mapping[str, int]) -> str:
    rows = [(name, str(size)) for name, size in parts.items()]
    return table(("part", "bytes"), [*rows, ("total", str(sum(parts.values())))])


def changes(found: Json) -> str:
    lines = [str(change) for change in found.get("changes") or ()]
    lines += [f"warning: {warning}" for warning in found.get("warnings") or ()]
    lines += [f"needs a restart: {path}" for path in found.get("restart") or ()]
    return "\n".join(lines) or "nothing changed"


def table(header: Sequence[str], rows: Iterable[Sequence[str]]) -> str:
    cells = [tuple(header), *(tuple(row) for row in rows)]
    widths = [max(len(row[column]) for row in cells) for column in range(len(header))]
    return "\n".join("  ".join(map(str.ljust, row, widths)).rstrip() for row in cells)


def _show(item: Json, key: str) -> str:
    value = item.get(key)
    return "-" if value in (None, "") else _clean(str(value))


def _clean(text: str) -> str:
    """Titles and reasons come from outside: a control character could rewrite what the terminal shows."""
    return "".join(character if character.isprintable() else " " for character in text)


def _since(item: Json, key: str, now: float) -> str:
    value = item.get(key)
    return age(now - value) if isinstance(value, int | float) and value else "-"


def _moment(value: Any) -> str:
    return (
        time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(value)) if isinstance(value, int | float) else "-"
    )


def _join(facts: Any) -> str:
    if isinstance(facts, Mapping):
        return ", ".join(f"{name} = {_show(facts, name)}" for name in facts)
    return _clean(", ".join(str(fact) for fact in facts) if isinstance(facts, list) else str(facts))


def _mapping(item: Json, key: str) -> Json:
    value = item.get(key)
    return value if isinstance(value, Mapping) else {}


def _items(item: Json, key: str) -> list[Json]:
    value = item.get(key)
    return [entry for entry in value if isinstance(entry, Mapping)] if isinstance(value, list) else []
