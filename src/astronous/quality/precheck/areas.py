"""Files changed outside the areas that the request declared.

Why: requests that share no area are built at the same time, so one that strays collides with work nobody compared.
"""

from astronous.quality.precheck.context import Context
from astronous.quality.precheck.globs import matches
from astronous.quality.precheck.model import Check, Item, rejecting, warning
from astronous.quality.roles.scope import outside


def check(context: Context) -> list[Check]:
    if not context.changes.compares_to_base:
        return []
    rules = context.config.areas
    items = [
        Item(path, f"outside the areas of the request ({', '.join(context.areas)}); undo this change")
        for path in outside(sorted(context.changes.status), context.areas)
        if not matches(path, rules.also)
    ]
    report = rejecting if rules.enforced else warning
    return [report("outside_areas", items)]
