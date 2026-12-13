"""Compares live branches with each other and with the base. Reads Git; sends nothing and stores nothing.

The cost follows what changed: only branches that share a file are compared, and an incremental scan reads
again only the branches that moved and their neighbors.
"""

import tempfile
from collections.abc import Collection, Iterable, Sequence
from itertools import combinations
from pathlib import Path

from astronous.common.errors import AstronousError, ConfigError
from astronous.quality.collision.compare import Classifier, SharedFile, printable
from astronous.quality.collision.git import Git, Place
from astronous.quality.collision.model import (
    BASE,
    SEVERITY_OF,
    Branch,
    BranchRecord,
    Collision,
    Report,
    Unchecked,
    UnreadableBranchError,
)
from astronous.quality.collision.repository import Repository
from astronous.quality.collision.revision import Revision, common_ancestor
from astronous.quality.collision.settings import Settings
from astronous.quality.collision.snapshot import commit_worktree, require_settled

# A file can vanish or a worktree can be removed while it is being read.
_READ_FAILURES = (AstronousError, OSError)


def scan(
    branches: Sequence[Branch],
    settings: Settings,
    changed: Collection[str] | None = None,
    previous: Report | None = None,
) -> Report:
    """Find every collision among the branches.

    Args:
        branches: All live branches. One that left the list leaves the report.
        settings: Rules and limits.
        changed: Names of the branches that moved since `previous`; None reads all of them again. Branches that
            are new, were unchecked, or touch a file the base changed are always read.
        previous: The report that `changed` refers to.

    Returns:
        The collisions, most serious first, and whatever could not be checked.

    Raises:
        ConfigError: Two branches share a name, or one uses the reserved name of the base.
    """
    _require_distinct_names(branches)
    with tempfile.TemporaryDirectory(prefix="astronous-collision-") as scratch:
        return _Scan(branches, settings, Path(scratch)).run(changed, previous or Report())


class _Scan:
    def __init__(self, branches: Sequence[Branch], settings: Settings, scratch: Path) -> None:
        self._branches = {branch.name: branch for branch in sorted(branches, key=lambda item: item.name)}
        self._settings = settings
        self._scratch = scratch
        self._classifier = Classifier(settings)
        self._repositories: dict[Path, Repository] = {}
        self._revisions: dict[str, Revision | None] = {}
        self._collisions: list[Collision] = []
        self._unchecked: list[Unchecked] = []

    def run(self, changed: Collection[str] | None, previous: Report) -> Report:
        kept = {name: record for name, record in previous.branches.items() if name in self._branches}
        due = self._due(changed, previous, kept)
        records = {name: record for name, record in kept.items() if name not in due}
        for name in sorted(due):
            if revision := self._open(name):
                records[name] = self._record(revision)
        for first, second in _pairs_sharing_a_file(records, due):
            self._compare_branches(first, second)
        if self._settings.compare_with_base:
            for name in sorted(due & records.keys()):
                self._compare_with_base(name)
        carried = [item for item in previous.collisions if _is_settled(item, records.keys() - due)]
        return Report(
            collisions=tuple(sorted([*carried, *self._collisions], key=_order)),
            unchecked=tuple(sorted(set(self._unchecked), key=lambda item: (item.sides, item.reason))),
            branches=dict(sorted(records.items())),
        )

    def _due(
        self, changed: Collection[str] | None, previous: Report, kept: dict[str, BranchRecord]
    ) -> set[str]:
        """Choose the branches to read again. Brings `kept` up to the current base."""
        if changed is None:
            return set(self._branches)
        in_doubt = {side for item in previous.unchecked for side in item.sides}
        due = (set(changed) | in_doubt | (self._branches.keys() - kept.keys())) & self._branches.keys()
        return due | self._touched_by_base(kept, skip=due)

    def _touched_by_base(self, kept: dict[str, BranchRecord], skip: set[str]) -> set[str]:
        touched = set()
        for name, record in sorted(kept.items()):
            if name in skip:
                continue
            try:
                # One Git call per repository, not per branch.
                repository = self._repositories.get(Path(record.repository)) or self._repository(
                    self._locate(self._branches[name])
                )
                base = repository.base()
                moved = repository.changed_files(record.base, base) if base != record.base else frozenset()
            except _READ_FAILURES:
                touched.add(name)  # reading it again reports why
                continue
            if moved and not {printable(path) for path in moved}.isdisjoint(record.files):
                touched.add(name)
            kept[name] = BranchRecord(record.repository, base, record.files)
        return touched

    def _open(self, name: str) -> Revision | None:
        if name not in self._revisions:
            try:
                self._revisions[name] = self._read(self._branches[name])
            except _READ_FAILURES as error:
                self._revisions[name] = None
                self._fail((name,), error)
        return self._revisions[name]

    def _read(self, branch: Branch) -> Revision:
        if not branch.path.is_dir():
            raise UnreadableBranchError(f"{branch.path} does not exist")
        place = self._locate(branch)
        repository = self._repository(place)
        git = repository.git_at(place.top)
        commit = git.resolve(branch.ref or "HEAD")
        if commit is None:
            raise UnreadableBranchError(f"{branch.ref or 'HEAD'} does not point to a commit in {branch.path}")
        if branch.ref is None and self._settings.include_uncommitted:
            require_settled(place.git_dir)
            index_file = repository.objects / "snapshot-index"
            commit = commit_worktree(git, commit, index_file, self._settings.max_file_bytes)
        return Revision(branch.name, repository, commit, repository.fork_points(repository.base(), commit))

    def _locate(self, branch: Branch) -> Place:
        return Git(branch.path, self._settings.git_timeout_seconds).locate()

    def _repository(self, place: Place) -> Repository:
        if place.common_dir not in self._repositories:
            self._repositories[place.common_dir] = Repository(place, self._scratch, self._settings)
        return self._repositories[place.common_dir]

    def _record(self, revision: Revision) -> BranchRecord:
        repository = revision.repository
        files = sorted(map(printable, revision.files_since(revision.fork_points[0])))
        return BranchRecord(str(repository.common_dir), repository.base(), tuple(files))

    def _compare_branches(self, first: str, second: str) -> None:
        ours, theirs = self._open(first), self._open(second)
        if ours is None or theirs is None:
            return
        try:
            if ours.repository is theirs.repository:
                self._compare(ours, theirs)
            elif theirs.repository.contains(ours.fork_points[0]) or ours.repository.contains(
                theirs.fork_points[0]
            ):
                raise UnreadableBranchError(
                    "the branches are in separate clones of one project; fetch both into one repository "
                    "and list them by `ref`"
                )
        except _READ_FAILURES as error:
            self._fail((first, second), error)

    def _compare_with_base(self, name: str) -> None:
        revision = self._open(name)
        if revision is None:
            return
        try:
            self._compare(revision, Revision(BASE, revision.repository, revision.repository.base()))
        except _READ_FAILURES as error:
            self._fail((name, BASE), error)

    def _compare(self, ours: Revision, theirs: Revision) -> None:
        repository = ours.repository
        ancestor = common_ancestor(ours, theirs)
        shared = [
            SharedFile(
                path,
                (ours.name, theirs.name),
                ours.pieces(path, ancestor),
                theirs.pieces(path, ancestor),
                opaque=ours.is_opaque(path, ancestor) or theirs.is_opaque(path, ancestor),
            ).without_identical_changes()
            for path in sorted(ours.files_since(ancestor) & theirs.files_since(ancestor))
        ]
        conflicts: frozenset[str] = frozenset()
        if any(map(self._classifier.may_conflict, shared)):
            conflicts = repository.conflicting_files(ours.commit, theirs.commit)
        for file in shared:
            self._collisions += self._classifier.classify(file, file.path in conflicts)

    def _fail(self, sides: tuple[str, ...], error: Exception) -> None:
        self._unchecked.append(Unchecked(sides, printable(str(error))))


def _pairs_sharing_a_file(records: dict[str, BranchRecord], due: set[str]) -> list[tuple[str, str]]:
    """Return the pairs worth comparing: they touch a common file and at least one was read again."""
    by_file: dict[str, list[str]] = {}
    for name, record in records.items():
        for path in record.files:
            by_file.setdefault(path, []).append(name)
    # LIMIT: a file edited by every branch still yields every pair; keep such files small or generated at merge.
    pairs = {
        (min(first, second), max(first, second))
        for names in by_file.values()
        for first, second in combinations(names, 2)
        if first in due or second in due
    }
    return sorted(pairs)


def _is_settled(collision: Collision, unchanged: Collection[str]) -> bool:
    return all(side == BASE or side in unchanged for side in collision.sides)


def _order(collision: Collision) -> tuple[int, str, tuple[str, str], str, str]:
    seriousness = list(SEVERITY_OF).index(collision.kind)
    return seriousness, collision.path, collision.sides, collision.scope, collision.key


def _require_distinct_names(branches: Iterable[Branch]) -> None:
    seen = {BASE}
    for branch in branches:
        if branch.name in seen:
            raise ConfigError(
                f"branch name '{branch.name}' is repeated or reserved; give each branch its own"
            )
        seen.add(branch.name)
