"""Fills folders with a project: plain, prepared by its commands, or copied from a template. Decides nothing."""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from astronous.common.files import read_json, write_json, write_text
from astronous.execution.workspaces import checkout
from astronous.execution.workspaces.cloning import (
    can_share,
    copy_tree,
    correct_mentions,
    find_mentions,
    size_of,
)
from astronous.execution.workspaces.environment import SharedCaches, command_environment, private_environment
from astronous.execution.workspaces.git import git_tree
from astronous.execution.workspaces.model import (
    Command,
    Limits,
    Ports,
    PrepareError,
    Project,
    Template,
    WorkspaceError,
)
from astronous.execution.workspaces.store import TEMPLATE_TREE, Store

_MENTIONS = "mentions.json"


@dataclass(frozen=True)
class _Trust:
    environment: Mapping[str, str]
    trusted: bool


class Filler:
    def __init__(self, store: Store, ports: Ports, limits: Limits) -> None:
        self._store = store
        self._ports = ports
        self._limits = limits

    def build_template(self, project: Project, commit: str, key: str) -> None:
        """Prepare a tree of the project's base and store it under its key. The caller holds the project's lock.

        Raises:
            WorkspaceError: Git or a prepare command failed. Nothing is left in the pool.
        """
        folder, claim = self._store.new_building()
        try:
            began = self._ports.timer()
            tree = folder / TEMPLATE_TREE
            checkout.create(project.repository, commit, tree)
            self._prepare_with_shared_caches(project, tree)
            seconds = self._ports.timer() - began
            now = self._ports.clock()
            mentions, fixed = find_mentions(tree, str(folder))
            write_json(folder / _MENTIONS, {"place": str(folder), "names": mentions})
            size, shares = size_of(tree), can_share(folder)
            self._store.save_template(
                Template(key, project.name, commit, seconds, size, shares, fixed, now, now), folder
            )
            self._ports.flush()
            with self._store.lock():
                # Inside the lock, so nobody sees it unclaimed; Windows renames no folder with an open file in it.
                claim.end()
                self._store.discard(self._store.template_folder(key))
                # The new place makes every path to the old one fail, so no copy can reach the template by mistake.
                folder.rename(self._store.template_folder(key))
        finally:
            claim.end()
            with self._store.lock():
                self._store.discard(folder)

    def copy_template(self, template: Template, tree: Path) -> int:
        """Copy a template to the working folder of a copy. Returns the bytes written."""
        source = self._store.template_folder(template.key)
        mentions = read_json(source / _MENTIONS)
        if not isinstance(mentions, dict):
            raise WorkspaceError(f"{source / _MENTIONS} is missing; remove the folder and it is built again")
        written = copy_tree(self._store.template_tree(template.key), tree, shares=template.shares)
        write_text(tree.parent / "git-config", (source / "git-config").read_text(encoding="utf-8"))
        place = mentions["place"]
        for old, new in ((str(Path(place, TEMPLATE_TREE)), tree), (place, tree.parent)):
            correct_mentions(tree, mentions["names"], old, str(new))
        return written

    def prepare_alone(self, project: Project, commit: str, tree: Path) -> str:
        """Prepare a commit nobody vouched for inside its own copy, away from every shared cache.

        Returns:
            Why it is not prepared, or nothing. The copy is usable either way: its agent may be the one to fix it.
        """
        checkout.create(project.repository, commit, tree)
        environment = {**command_environment(project), **private_environment(project, tree.parent)}
        try:
            self._prepare(project, tree, _Trust(environment, trusted=False))
        except PrepareError as error:
            git_tree(tree, "reset", "--quiet", "--hard")
            return str(error)
        return ""

    def _prepare_with_shared_caches(self, project: Project, tree: Path) -> None:
        if not project.prepare:
            return
        caches = SharedCaches(self._store.root / "caches", project)
        environment = {**command_environment(project), **caches.open()}
        try:
            self._prepare(project, tree, _Trust(environment, trusted=True))
        finally:
            if caches.close() > self._limits.cache:
                self._store.discard(caches.root)

    def _prepare(self, project: Project, tree: Path, trust: _Trust) -> None:
        for arguments in project.prepare:
            ended = self._ports.run(
                Command(arguments, tree, trust.environment, project.timeout_s, trust.trusted)
            )
            if ended.exit_code:
                detail = ended.output[-1000:] or "it printed nothing"
                raise PrepareError(f"{' '.join(arguments)} failed (exit {ended.exit_code}): {detail}")
        if changed := checkout.settle(tree):
            raise PrepareError(
                f"the prepare commands of {project.name} changed files of the project: {changed}; use commands "
                "that only install, such as one that respects the lock file"
            )
