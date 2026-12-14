"""Stacks the branches of a batch, one merge commit each, and takes out the ones that do not fit."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from fnmatch import fnmatchcase

from astronous.quality.merge_train.git import MergeAttempt, Repository, printable
from astronous.quality.merge_train.model import (
    Batch,
    BatchState,
    Branch,
    Candidate,
    Ejection,
    EjectionKind,
    Union,
)
from astronous.quality.merge_train.settings import Settings, UniqueDeclaration
from astronous.quality.merge_train.store import Store
from astronous.quality.merge_train.unions import (
    NotAdditiveError,
    first_conflict,
    join_additions,
    repeated_declarations,
)

_MAX_EXCERPT_CHARS = 4000
_MAX_FILES = 20


def without(batch: Batch, ejections: Sequence[Ejection]) -> Batch:
    """Take branches out, keep the stack below the first of them, and queue the rest to be stacked again."""
    gone = {item.id for item in ejections}
    kept = next((index for index, item in enumerate(batch.branches) if item.id in gone), len(batch.branches))
    queued = tuple(
        replace(item, stacked_commit="")
        for item in batch.branches[kept:] + batch.queued
        if item.id not in gone
    )
    remaining = {item.id for item in batch.branches[:kept]}
    return replace(
        batch,
        branches=batch.branches[:kept],
        queued=queued,
        ejections=(*batch.ejections, *ejections),
        unions=tuple(item for item in batch.unions if item.branch in remaining),
        tested_commit="",
        approved_by="",
    )


def to_branch(candidate: Candidate) -> Branch:
    return Branch(candidate.id, candidate.commit, candidate.depends_on)


@dataclass
class _RefusedError(Exception):
    """The branch does not enter the stack."""

    kind: EjectionKind
    reason: str
    files: tuple[str, ...] = ()
    excerpt: str = ""
    patterns: tuple[str, ...] = ()
    """Where a rival may have acted, when that is wider than `files`."""


class Stacker:
    def __init__(self, repository: Repository, store: Store, settings: Settings) -> None:
        self._repository = repository
        self._store = store
        self._settings = settings

    def stack(self, batch: Batch) -> Batch:
        """Merge every queued branch, saving after each one, so that a crash resumes at the next."""
        while batch.queued:
            branch, *rest = batch.queued
            batch = replace(batch, state=BatchState.ASSEMBLING, queued=tuple(rest))
            try:
                stacked, unions = self._merge(batch, branch)
                batch = replace(batch, branches=(*batch.branches, stacked), unions=(*batch.unions, *unions))
                self._repository.keep(batch.number, batch.head)
            except _RefusedError as refusal:
                batch = replace(batch, ejections=(*batch.ejections, self._ejection(batch, branch, refusal)))
            batch = self._store.save(batch)
        return batch

    def _merge(self, batch: Batch, branch: Branch) -> tuple[Branch, tuple[Union, ...]]:
        self._require_dependencies(batch, branch)
        self._require_new(batch, branch)
        attempt = self._repository.try_merge(batch.head, branch.commit)
        tree = self._resolve(attempt)
        if tree == self._repository.tree_of(batch.head):
            files = self._repository.changed_files(f"{batch.base}...{branch.commit}")
            raise _RefusedError(
                EjectionKind.EMPTY,
                "changes nothing: its content came in another way, or the commit lacks the work",
                files,
            )
        for declaration in self._settings.unique_declarations:
            self._require_unique(batch.head, branch.commit, tree, declaration)
        message = f"Merge {branch.id} (batch {batch.number})"
        commit = self._repository.commit_merge(tree, (batch.head, branch.commit), message)
        unions = tuple(Union(branch.id, printable(file)) for file in attempt.conflicts)
        return replace(branch, stacked_commit=commit), unions

    def _require_dependencies(self, batch: Batch, branch: Branch) -> None:
        gone = [
            item.id
            for item in batch.ejections
            if item.id in branch.depends_on and not self._came_anyway(batch, item)
        ]
        if gone:
            raise _RefusedError(
                EjectionKind.DEPENDENCY, f"depends on {', '.join(gone)}, which left the batch"
            )

    def _came_anyway(self, batch: Batch, ejection: Ejection) -> bool:
        if ejection.kind is EjectionKind.CONTAINED:
            return self._repository.is_ancestor(ejection.commit, batch.head)
        return ejection.kind is EjectionKind.MERGED

    def _require_new(self, batch: Batch, branch: Branch) -> None:
        if not self._repository.is_ancestor(branch.commit, batch.head):
            return
        if self._repository.is_in_target(branch.commit):
            raise _RefusedError(EjectionKind.MERGED, "already in the target")
        raise _RefusedError(
            EjectionKind.CONTAINED, "comes inside another branch of the stack and lands with it"
        )

    def _resolve(self, attempt: MergeAttempt) -> str:
        if not attempt.conflicts and not attempt.has_other_conflicts:
            return attempt.tree
        joined: dict[str, str] = {}
        problems = ["files were moved, deleted or replaced"] if attempt.has_other_conflicts else []
        for file in () if problems else attempt.conflicts:
            try:
                joined[file] = self._join(attempt, file)
            except NotAdditiveError as error:
                problems.append(f"{file}: {error}")
        if problems:
            raise self._conflict(attempt, problems)
        return self._repository.replace_files(attempt.tree, joined)

    def _join(self, attempt: MergeAttempt, file: str) -> str:
        if not any(fnmatchcase(file, pattern) for pattern in self._settings.union_files):
            raise NotAdditiveError("both sides changed the same place")
        if file not in attempt.two_sided:
            raise NotAdditiveError("created or deleted on one side")
        text = self._repository.read_file(attempt.tree, file)
        if text is None:
            raise NotAdditiveError("not a text file")
        return join_additions(text)

    def _conflict(self, attempt: MergeAttempt, problems: list[str]) -> _RefusedError:
        excerpt = ""
        readable = [file for file in attempt.conflicts if file in attempt.two_sided]
        if readable and not attempt.has_other_conflicts:
            text = self._repository.read_file(attempt.tree, readable[0])
            excerpt = first_conflict(text or "", _MAX_EXCERPT_CHARS)
        return _RefusedError(EjectionKind.CONFLICT, "; ".join(problems[:6]), attempt.conflicts, excerpt)

    def _require_unique(self, ours: str, theirs: str, tree: str, declaration: UniqueDeclaration) -> None:
        """Catch two branches that declare the same name in different places: Git merges that cleanly."""
        changed = self._repository.changed_files(f"{ours}...{theirs}", declaration.files)
        if not changed:
            return
        found = [
            self._repository.matches(revision, declaration.pattern, declaration.files)
            for revision in (tree, ours, theirs)
        ]
        repeated = repeated_declarations(*found)
        if repeated:
            reason = f"declared twice after the merge: {', '.join(repeated[:6])}"
            raise _RefusedError(EjectionKind.CONFLICT, reason, changed, patterns=declaration.files)

    def _ejection(self, batch: Batch, branch: Branch, refusal: _RefusedError) -> Ejection:
        rivals = self._rivals(batch, refusal) if refusal.files else ()
        reason = refusal.reason
        if refusal.kind is EjectionKind.CONFLICT:
            names = ", ".join(item.id for item in rivals) or "the target"
            reason = f"conflicts with {names}: {reason}"
        return Ejection(
            id=branch.id,
            commit=branch.commit,
            kind=refusal.kind,
            reason=printable(reason),
            files=tuple(map(printable, refusal.files[:_MAX_FILES])),
            excerpt=refusal.excerpt,
            against=tuple((item.id, item.commit) for item in rivals),
        )

    def _rivals(self, batch: Batch, refusal: _RefusedError) -> tuple[Branch, ...]:
        """Return the branches not yet in the target that changed the contested files."""
        return tuple(item for item in self._below(batch) if self._acted_on(item, refusal))

    def _below(self, batch: Batch) -> Iterable[Branch]:
        parent = self._store.get(batch.parent) if batch.parent else None
        waiting = parent.branches if parent and parent.state is BatchState.READY else ()
        return (*waiting, *batch.branches)

    def _acted_on(self, branch: Branch, refusal: _RefusedError) -> bool:
        merge = branch.stacked_commit
        changed = self._repository.changed_files(f"{merge}^1..{merge}", refusal.patterns)
        return bool(changed) if refusal.patterns else bool(set(changed) & set(refusal.files))
