"""Leftover merge-conflict markers in added lines.

`=======` alone is not a marker: Markdown uses it under titles. A real conflict always has the other two.
"""

import re

from astronous.quality.precheck.context import Context
from astronous.quality.precheck.model import Check, Item, rejecting

_MARKER = re.compile(r"(?:<{7}|>{7}|\|{7})(?: |$)")


def check(context: Context) -> list[Check]:
    items = []
    for path in sorted(context.changes.status):
        line = next(
            (number for number, text in context.changes.added_lines(path) if _MARKER.match(text)), None
        )
        if line is not None:
            items.append(Item(path, "merge-conflict marker left in the file; resolve the conflict", line))
    return [rejecting("conflict_marker", items)]
