"""Compares the delivered requests of a project while their batch does not exist yet, and reports who collides.

The comparison is `quality.collision`. It runs only when `rules.collision` is declared, and reads again only what moved.
"""

import hashlib
import logging
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from astronous.common.errors import AstronousError
from astronous.quality.collision import BASE, Branch, Collision, Report, build_settings, scan
from astronous.worker.workspace import Repository

LOG = logging.getLogger(__name__)
_REQUEST = "request/"


@dataclass
class _Seen:
    looked_at: tuple[str, frozenset[tuple[str, str]]] = ("", frozenset())
    """The base and the delivered commits that `report` compares."""
    report: Report = field(default_factory=Report)


class CollisionWatch:
    """Keeps the last comparison of each project."""

    def __init__(self) -> None:
        self._seen: dict[str, _Seen] = {}

    def find(
        self, item: Mapping[str, Any], repository: Repository, base: str
    ) -> tuple[list[dict[str, Any]], str] | None:
        """Return who collides with whom and in which files, and a name for exactly that answer.

        Every commit of `item` must be in `repository`. None means that nobody asked, or that Git gave no answer.
        """
        rules = item.get("collision")
        if rules is None:
            return None
        commits = {
            str(one["subject"]): str(one["commit"])
            for one in item.get("commits") or ()
            if str(one["subject"]).startswith(_REQUEST)
        }
        seen = self._seen.setdefault(str(item["project"]), _Seen())
        settings = replace(build_settings(rules), base_refs=(base,))
        now = (base, frozenset(commits.items()))
        if now != seen.looked_at:
            branches = [Branch(name, repository.path, commit) for name, commit in commits.items()]
            changed = {name for name, _ in now[1] - seen.looked_at[1]}
            try:
                # LIMIT: the round that proves merges waits for this one; give it a thread when a comparison is slow.
                seen.report = scan(branches, settings, changed, seen.report)
            except (AstronousError, OSError) as error:
                LOG.warning("the open requests of %s were not compared: %s", item["project"], error)
                return None
            seen.looked_at = now
            for one in seen.report.unchecked:
                LOG.warning("%s could not be compared: %s", " and ".join(one.sides), one.reason)
        return _by_pair(seen.report.at_least(settings.notice_severity))


def _by_pair(collisions: tuple[Collision, ...]) -> tuple[list[dict[str, Any]], str]:
    files: dict[tuple[str, str], set[str]] = {}
    for one in collisions:
        files.setdefault(one.sides, set()).add(one.path)
    found = [
        {"requests": [side for side in sides if side != BASE], "files": sorted(paths)}
        for sides, paths in sorted(files.items())
    ]
    return found, hashlib.sha256(repr(found).encode()).hexdigest()[:16]
