"""Gives each job its copy of the project and takes it back when the job ends.

A project with `workspace` gets copies from the pool, which share their content on disk. Any other gets a plain checkout
in the job's folder, which goes with that folder. A copy with work that is not in the repository is never deleted.
"""

import hashlib
import logging
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from astronous.common.errors import AstronousError
from astronous.common.files import read_json, write_json
from astronous.execution.system import link_folder
from astronous.execution.workspaces import (
    LeaseError,
    Pool,
    Ports,
    Project,
    Request,
    Workspace,
    parse_project,
    parse_settings,
    run_command,
)
from astronous.worker.workspace import Repositories, Repository

LOG = logging.getLogger(__name__)
_RECORD = "copies.json"
_TEMPLATE_POLL_S = 0.5


@dataclass(frozen=True)
class Wanted:
    project: str
    commit: str
    base: str
    """Commit of the target branch, the only one whose prepare commands are trusted; empty when nobody knows it."""
    folder: Path
    """The folder of the job, which remembers what to give back."""
    tree: Path
    """Where the job finds its copy: a link to a folder whose name no other copy in use has."""
    has_work: bool = False
    """Whether somebody may write there what exists nowhere else."""


@dataclass(frozen=True)
class Place:
    """What comes with a copy, besides its files."""

    environment: Mapping[str, str] = field(default_factory=dict)
    readable: tuple[Path, ...] = ()
    writable: tuple[Path, ...] = ()
    problem: str = ""
    """Why the dependencies are not installed; empty when they are, or when there are none."""


class Copies:
    def __init__(self, root: Path, jobs: Path, repositories: Repositories) -> None:
        self._root = root
        self._jobs = jobs
        self._repositories = repositories
        self._settings = parse_settings({})
        self._projects: Mapping[str, tuple[Project, Repository]] = {}

    def use(self, limits: Mapping[str, Any], projects: Mapping[str, Mapping[str, Any]]) -> None:
        """Replace the configuration. Copies in use are not touched.

        Raises:
            ConfigError: A value is wrong.
        """
        found = {}
        for name, given in projects.items():
            repository = self._repositories.get(str(given["repository"]))
            values = {
                **given["workspace"],
                "repository": str(repository.path.absolute()),
                "base": given["base"],
            }
            found[name] = (parse_project(name, values), repository)
        self._settings, self._projects = parse_settings(limits), found

    def shares(self, project: str) -> bool:
        """Tell whether the copies of a project come from the pool."""
        return project in self._projects

    def check_out(self, wanted: Wanted, repository: Repository, wait: Callable[[float], bool]) -> Place:
        """Put a copy at `wanted.commit` behind `wanted.tree`. The same place asked again after a crash is the same copy.

        Args:
            wanted: What, and where.
            repository: The local repository that has the commit.
            wait: Sleeps at most so many seconds; true when the job has to stop.

        Raises:
            AstronousError: Git failed, or the limits are reached and only copies in use are left.
        """
        if not self.shares(wanted.project):
            # A link here too, because tools take the name of the folder they run in as an identity.
            own = plain_copy(wanted.project, wanted.tree)
            repository.check_out(wanted.commit, own)
            _link(wanted.tree, own)
            return Place()
        project, _ = self._projects[wanted.project]
        repository.require([commit for commit in (wanted.commit, wanted.base) if commit])
        pool = self._pool()
        if wanted.base:
            _require_template(pool, project, wanted.base, wait)
        # Written before, so that a crash in between leaves a name too many and not a copy nobody gives back.
        self._remember(wanted)
        leased = pool.lease(Request(project, wanted.commit, str(wanted.tree)))
        _link(wanted.tree, leased.path)
        return _describe(leased)

    def place_of(self, project: str, tree: Path, commit: str) -> Place:
        """Return what came with a copy that another job left for its session."""
        if self.shares(project):
            pool = self._pool()
            for copy in pool.store.copies():
                if copy.holder and pool.store.tree(copy) == tree:
                    return _describe(pool.lease(Request(self._projects[project][0], commit, copy.holder)))
        return Place()

    def give_back(self, folder: Path) -> None:
        """Return every copy of a job. One with work that is not in the repository stays, for a person to look at."""
        pool = self._pool()
        for holder, has_work in read_json(folder / _RECORD, {}).items():
            if not has_work:
                pool.discard(holder)
                continue
            # It may be back already: a crash can come between the return and the end of this record.
            with suppress(LeaseError):
                if kept := pool.release(holder).kept:
                    LOG.warning(
                        "a copy of %s stays: %s; see `astronous workspaces status`", folder.name, kept
                    )
        (folder / _RECORD).unlink(missing_ok=True)

    def look_after(self) -> None:
        """Keep the copies of known jobs, take back the others, and prepare the next ones for the base of now."""
        pool = self._pool()
        # In this order: after a long sleep every lease has ended, also those of agents that still work.
        pool.renew({holder for path in self._jobs.glob(f"*/{_RECORD}") for holder in read_json(path, {})})
        pool.recover()
        for name, (project, repository) in self._projects.items():
            try:
                tip = repository.remote_tip(project.base.removeprefix("origin/"))
                if tip:
                    repository.require([tip])
                    pool.warm(project, tip)
            except AstronousError as error:
                LOG.warning("copies of %s could not be prepared: %s", name, error)

    def _remember(self, wanted: Wanted) -> None:
        path = wanted.folder / _RECORD
        write_json(path, {**read_json(path, {}), str(wanted.tree): wanted.has_work})

    def _pool(self) -> Pool:
        # The disk is its only memory, so a new one knows the same.
        return Pool(self._root, self._settings, Ports(run_command))


def plain_copy(project: str, tree: Path) -> Path:
    """Return where the plain checkout behind `tree` is."""
    place = hashlib.sha256(str(tree.absolute()).encode()).hexdigest()[:8]
    return tree.with_name(f"{project}-{place}")


def _link(place: Path, target: Path) -> None:
    place.unlink(missing_ok=True)
    place.parent.mkdir(parents=True, exist_ok=True)
    link_folder(place, target.absolute())


def _require_template(pool: Pool, project: Project, base: str, wait: Callable[[float], bool]) -> None:
    """Build the shared content first: without it every copy would be a whole one."""
    try:
        while not pool.has_template(project, base):
            if not pool.warm(project, base, ready=0).busy:
                return
            if wait(_TEMPLATE_POLL_S):
                return
    except AstronousError as error:
        # The job still gets a copy, with the reason in `problem`, because it may be the one to fix it.
        LOG.warning("%s could not be prepared: %s", project.name, error)


def _describe(leased: Workspace) -> Place:
    mine = leased.path.parent
    writable = {Path(value) for value in leased.environment.values() if Path(value).is_relative_to(mine)}
    return Place(leased.environment, leased.read_only, tuple(sorted(writable)), leased.problem)
