"""Creates a checkout that borrows its objects, moves it to a commit, and finds work that exists nowhere else.

Every checkout is a repository of its own: a linked worktree would share configuration, hooks and branches with the
others, and what one agent writes there would run for the next.
"""

import re
from pathlib import Path

from astronous.common.files import write_text
from astronous.execution.system import GIT_CORE_SETTINGS
from astronous.execution.workspaces.git import git, git_tree
from astronous.execution.workspaces.model import GitError

_COMMIT = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
_NO_PUSH = "/dev/null/work-is-published-by-the-factory"


def require_commit(commit: str) -> None:
    """Raises `GitError` unless the text is a full commit hash."""
    if not _COMMIT.fullmatch(commit):
        raise GitError(f"a full commit hash is needed, not {commit!r}")


def resolve(repository: Path, name: str) -> str:
    """Return the commit a branch, tag or hash points to now."""
    return git(repository, "rev-parse", "--verify", "--end-of-options", f"{name}^{{commit}}").strip()


def create(repository: Path, commit: str, tree: Path) -> None:
    """Create `tree` with the files of `commit` on no branch, and keep its settings beside it.

    Raises:
        GitError: The repository is shallow, or does not have the commit.
    """
    require_commit(commit)
    facts = git(
        repository, "rev-parse", "--is-shallow-repository", "--show-object-format", "--git-path", "objects"
    )
    shallow, object_format, objects = facts.splitlines()
    if shallow == "true":
        raise GitError(f"{repository} is a shallow clone; run `git fetch --unshallow` there first")
    folder = tree.parent
    git(folder, "init", "--quiet", "--template=", f"--object-format={object_format}", "--", str(tree))
    # Forward slashes: the one form every Git reads in this file, Git for Windows included (`C:/...`).
    borrowed = (repository / objects).resolve().as_posix()
    write_text(tree / ".git" / "objects" / "info" / "alternates", f"{borrowed}\n")
    settings = tree / ".git" / "config"
    write_text(settings, settings.read_text(encoding="utf-8") + _settings(repository))
    write_text(folder / "git-config", settings.read_text(encoding="utf-8"))
    move(tree, commit)


def move(tree: Path, commit: str) -> None:
    """Put the checkout on a commit. Ignored files, such as installed dependencies, stay."""
    require_commit(commit)
    git_tree(tree, "checkout", "--quiet", "--force", "--detach", commit)


def settle(tree: Path) -> str:
    """Hide the new files left by the prepare commands from `git status`.

    Returns:
        The tracked files they changed, which a person must fix; empty when there are none.
    """
    entries = [
        entry for entry in git_tree(tree, "status", "--porcelain", "-z", "--no-renames").split("\0") if entry
    ]
    changed = [entry[3:] for entry in entries if not entry.startswith("??")]
    created = [entry[3:] for entry in entries if entry.startswith("??")]
    if created:
        write_text(tree / ".git" / "info" / "exclude", "".join(f"/{_literal(name)}\n" for name in created))
    return ", ".join(changed[:5])


def unpublished_work(tree: Path, repository: Path) -> str:
    """Say what in `tree` would be lost with it; empty when everything is in `repository`.

    The agent could write to the tree's Git settings, which can name programs to run, so they are restored first.
    """
    if not tree.exists() and not tree.is_symlink():
        return ""
    inner = tree / ".git"
    if tree.is_symlink() or inner.is_symlink() or not inner.is_dir() or (inner / "commondir").exists():
        return "its Git folder was replaced, so its work cannot be checked"
    try:
        write_text(inner / "config", (tree.parent / "git-config").read_text(encoding="utf-8"))
        if git_tree(tree, "status", "--porcelain", "--ignore-submodules=dirty"):
            return "it has files that were never committed"
        tips = git_tree(tree, "rev-parse", "HEAD").split()
        tips += git_tree(tree, "for-each-ref", "--format=%(objectname)").split()
        known = git(repository, "cat-file", "--batch-check", sent="\n".join(dict.fromkeys(tips)) + "\n")
    except (GitError, OSError) as error:
        return f"its work cannot be checked: {error}"
    lost = [line.split()[0] for line in known.splitlines() if line.endswith(" missing")]
    return f"commit {lost[0]} is not in {repository}" if lost else ""


def _literal(name: str) -> str:
    return re.sub(r"([\\*?\[\]!# ])", r"\\\1", name)


def _settings(repository: Path) -> str:
    address = str(repository).replace("\\", "\\\\").replace('"', '\\"')
    # A copy has new inodes and change times; without these two, Git would read every file again.
    return (
        f"[core]\n\tcheckStat = minimal\n\ttrustctime = false\n{GIT_CORE_SETTINGS}[gc]\n\tauto = 0\n"
        f'[remote "origin"]\n\turl = "{address}"\n\tpushurl = {_NO_PUSH}\n'
    )
