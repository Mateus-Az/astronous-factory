"""Reads everything a pack needs from disk and git into `Facts`. The only module that touches either.

It reads only; it never edits a workspace, a queue or a message. A source that is missing or broken becomes a
warning, so one bad file cannot stop the pack.
"""

import hashlib
import os
import re
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from astronous.common.errors import AstronousError, ConfigError
from astronous.common.files import read_json, read_yaml
from astronous.knowledge.messaging import MessageStore
from astronous.planning.context_pack.model import (
    Delivery,
    Facts,
    Keep,
    Lesson,
    LogTail,
    Message,
    Neighbor,
    RuleFile,
    TargetFile,
    Task,
    WorkspaceState,
)
from astronous.planning.context_pack.select import BROADCAST
from astronous.planning.context_pack.settings import Settings
from astronous.planning.context_pack.text import is_denied

Git = Callable[[Path, Sequence[str]], str | None]
"""Runs one git command in a workspace; returns its output, or None when the command fails."""

_TASK_ID = re.compile(r"[A-Za-z0-9][\w.-]*")
_SAFE_GIT = ("-c", "core.quotepath=false", "-c", "core.fsmonitor=false", "-c", "log.showSignature=false")
_RECENT_REPORTS = 3
_MOST_AREA_FILES = 40
"""A longer list costs more than the search it saves."""


class UnknownTaskError(ConfigError):
    """The task is neither in the tasks file nor in the input file."""


@dataclass(frozen=True)
class Runtime:
    """What the pack reads from outside: where the data lives, the clock and git."""

    home: Path
    user_home: Path
    now: float
    git: Git


def run_git(workspace: Path, args: Sequence[str]) -> str | None:
    """Run git read-only in `workspace`. LIMIT: one process per call; lift with a shared index of touched files.

    The workspace belongs to an agent, so its own configuration must not run programs: the options in `_SAFE_GIT`
    switch off the ones `status` and `log` would start. Names are returned unquoted and undecodable bytes replaced.
    """
    try:
        done = subprocess.run(
            ["git", "-C", str(workspace), *_SAFE_GIT, *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
            env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"},
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def is_task_id(task_id: str) -> bool:
    """True when the id can be put in a path without leaving the directory it is joined to."""
    return _TASK_ID.fullmatch(task_id) is not None


def check_task_id(task_id: str) -> str:
    """Return the id if it is safe to put in a path.

    Raises:
        ConfigError: The id could escape the data directory.
    """
    if not is_task_id(task_id):
        raise ConfigError(f"task id {task_id!r} may only use letters, digits, '.', '_' and '-'")
    return task_id


def gather(
    task_id: str, mode: str, settings: Settings, runtime: Runtime, overrides: Mapping[str, Any]
) -> Facts:
    """Collect the facts for one task. `overrides` replace what would be discovered on disk.

    Raises:
        UnknownTaskError: The task cannot be found.
    """
    return _Reader(settings, runtime, overrides).facts(check_task_id(task_id), mode)


class _Reader:
    """Reads the facts for one task; every source that fails adds a warning instead of stopping."""

    def __init__(self, settings: Settings, runtime: Runtime, overrides: Mapping[str, Any]) -> None:
        self.settings = settings
        self.runtime = runtime
        self.overrides = overrides
        self.warnings: list[str] = []

    def facts(self, task_id: str, mode: str) -> Facts:
        settings, overrides = self.settings, self.overrides
        tasks = self._tasks()
        task = _task(task_id, tasks, overrides)
        workspace = Path(
            overrides.get("workspace") or task.workspace or self._path(settings.workspace, task.id)
        )
        notes_dir = Path(task.notes_dir) if task.notes_dir else self._path(settings.notes_dir, task.id)
        state = self._workspace(workspace, str(overrides.get("base_sha") or ""))
        reports = mode != "build"
        return Facts(
            task=task,
            workspace=workspace,
            state=state,
            messages=self._messages(task.id),
            lessons=self._lessons(),
            neighbors=self._neighbors(task, tasks, state.base_ref if state else ""),
            rules=self._rules(task.id),
            deliveries=self._deliveries(task),
            own_requests=self._note(notes_dir, settings.requests_file),
            own_contract=self._note(notes_dir, settings.contract_file),
            notes=self._note(notes_dir, settings.notes_file),
            blocked=self._note(notes_dir, settings.blocked_file) if mode == "resume" else "",
            findings=self._findings(notes_dir) if reports else (),
            gate_report=self._latest_report(notes_dir) if reports else "",
            targets=_targets(overrides.get("target_files"), workspace, settings),
            logs=_logs(overrides.get("logs")),
            warnings=tuple(self.warnings),
            area_files=_area_files(workspace, task.areas, settings, self.runtime.git),
        )

    def _path(self, template: str, task_id: str = "") -> Path:
        return self.settings.resolve(template, self.runtime.home, task_id)

    def _note(self, notes_dir: Path, name: str) -> str:
        return _read(notes_dir, notes_dir / name, self.settings.max_read_bytes, "tail")

    def _files(self, notes_dir: Path, pattern: str) -> list[Path]:
        """Files of the notes directory that match `pattern`, in natural order, never a link that leaves it."""
        return sorted(
            (path for path in notes_dir.glob(pattern) if _is_inside(notes_dir, path)), key=_natural_key
        )

    def _load(self, path: Path) -> Any:
        try:
            return read_json(path) if path.suffix == ".json" else read_yaml(path)
        except (AstronousError, OSError, ValueError) as error:
            self.warnings.append(f"{path} could not be read: {error}")
            return None

    def _tasks(self) -> tuple[Mapping[str, Any], ...]:
        document = self._load(self._path(self.settings.tasks_file))
        entries = document.get("tasks") if isinstance(document, Mapping) else document
        return tuple(
            entry
            for entry in self._sequence(entries, "tasks")
            if isinstance(entry, Mapping) and entry.get("id")
        )

    def _sequence(self, value: Any, name: str) -> tuple[Any, ...]:
        """A list from a source; anything else is a warning, so one bad field never stops the pack."""
        if value is None:
            return ()
        if isinstance(value, list | tuple):
            return tuple(value)
        self.warnings.append(f"{name} must be a list, not {type(value).__name__}; it was ignored")
        return ()

    def _workspace(self, workspace: Path, known_sha: str) -> WorkspaceState | None:
        state = _read_workspace(workspace, self.settings, self.runtime.git, known_sha)
        if state is None:
            self.warnings.append(f"workspace is missing or not a git checkout: {workspace}")
        return state

    def _messages(self, task_id: str) -> tuple[Message, ...]:
        raw = self.overrides.get("messages")
        if raw is None:
            folder = self._path(self.settings.messages_dir, task_id)
            if not folder.is_dir():
                self.warnings.append(f"no messages directory: {folder}")
            raw = self._inbox(folder, task_id)
        return tuple(
            Message.from_mapping(item)
            for item in self._sequence(raw, "messages")
            if isinstance(item, Mapping)
        )

    def _inbox(self, folder: Path, task_id: str) -> list[Any]:
        """Read what `messaging` keeps for this task and, beside it, for everybody; not what was cancelled or confirmed."""
        store = MessageStore(folder.parent.parent)
        cancelled = store.cancelled_ids()
        paths = [*self._message_files(folder), *self._message_files(folder.with_name(BROADCAST))]
        return [
            self._load(path)
            for path in paths
            if path.stem not in cancelled and store.receipt(path.stem, task_id).confirmed_at is None
        ]

    def _message_files(self, folder: Path) -> list[Path]:
        """The message files of a folder, never a link that leaves it."""
        paths = sorted(folder.glob("*.json")) if folder.is_dir() else []
        for path in paths:
            if not _is_inside(folder, path):
                self.warnings.append(f"{path} leads outside {folder} and was not read")
        return [path for path in paths if _is_inside(folder, path)]

    def _lessons(self) -> tuple[Lesson, ...]:
        raw = self.overrides.get("lessons")
        if raw is None:
            path = self._path(self.settings.lessons_file)
            raw = self._load(path)
            if raw is None and not path.is_file():
                self.warnings.append(f"no lessons file: {path}")
        if isinstance(raw, Mapping):
            raw = raw.get("lessons", raw)
        if isinstance(raw, Mapping):
            raw = [{"id": key, **value} for key, value in raw.items() if isinstance(value, Mapping)]
        return tuple(
            Lesson.from_mapping(item) for item in self._sequence(raw, "lessons") if isinstance(item, Mapping)
        )

    def _neighbors(
        self, task: Task, tasks: Sequence[Mapping[str, Any]], base_ref: str
    ) -> tuple[Neighbor, ...]:
        """Running tasks other than this one. LIMIT: two git calls per running neighbor; lift with a shared index."""
        if "neighbors" in self.overrides:
            given = self._sequence(self.overrides["neighbors"], "neighbors")
            return tuple(Neighbor.from_mapping(i) for i in given if isinstance(i, Mapping))
        neighbors = []
        for entry in tasks:
            other = Task.from_mapping(entry)
            if other.id == task.id or other.state not in self.settings.active_states:
                continue
            if not is_task_id(other.id):
                self.warnings.append(f"neighbor {other.id!r} skipped: its id could escape the data directory")
                continue
            workspace = (
                Path(other.workspace) if other.workspace else self._path(self.settings.workspace, other.id)
            )
            changed = _changed_files(workspace, self.runtime.git, base_ref)
            if changed is None:
                self.warnings.append(f"neighbor {other.id} has no readable workspace: {workspace}")
            notes_dir = (
                Path(other.notes_dir) if other.notes_dir else self._path(self.settings.notes_dir, other.id)
            )
            touched = tuple(n for n in changed or () if not is_denied(n, self.settings.denied_paths))
            neighbors.append(
                Neighbor(other.id, other.areas, touched, self._note(notes_dir, self.settings.requests_file))
            )
        return tuple(neighbors)

    def _rules(self, task_id: str) -> tuple[RuleFile, ...]:
        rules = []
        for template in self.settings.rules_files:
            path = self._path(template, task_id)
            try:
                with path.open("rb") as stream:
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()[:12]
                    rules.append(RuleFile(str(path), digest, os.fstat(stream.fileno()).st_mtime))
            except OSError:
                self.warnings.append(f"shared rules file not found: {path}")
        return tuple(rules)

    def _deliveries(self, task: Task) -> tuple[Delivery, ...]:
        deliveries = []
        for predecessor in task.predecessors:
            folder = self._path(self.settings.notes_dir, check_task_id(predecessor))
            path = folder / self.settings.delivery_file
            text = _read(folder, path, self.settings.max_read_bytes, "head") if path.is_file() else None
            if text is None:
                self.warnings.append(f"predecessor {predecessor} has no delivery file: {path}")
            deliveries.append(Delivery(predecessor, str(path), text))
        return tuple(deliveries)

    def _findings(self, notes_dir: Path) -> tuple[str, ...]:
        lines: list[str] = []
        for path in self._files(notes_dir, self.settings.findings_glob)[-_RECENT_REPORTS:]:
            document = self._load(path)
            found = document.get("findings") if isinstance(document, Mapping) else None
            for item in self._sequence(found, f"findings of {path.name}"):
                if isinstance(item, Mapping):
                    where = f"{item.get('file')}:{item.get('line')}"
                    lines.append(
                        f"- {item.get('severity')} {where} {item.get('problem')} -> {item.get('fix')}"
                    )
        return tuple(lines)

    def _latest_report(self, notes_dir: Path) -> str:
        reports = self._files(notes_dir, self.settings.gate_glob)
        return _read(notes_dir, reports[-1], self.settings.max_read_bytes, "tail") if reports else ""


def _is_inside(root: Path, path: Path) -> bool:
    try:
        return path.resolve().is_relative_to(root.resolve())
    except (OSError, RuntimeError):
        return False


def _natural_key(path: Path) -> list[str | int]:
    """Sort `gate-9.md` before `gate-10.md`."""
    return [int(part) if index % 2 else part for index, part in enumerate(re.split(r"(\d+)", path.name))]


def _read(root: Path, path: Path, limit: int, keep: Keep) -> str:
    """Read at most `limit` bytes from the start or the end of a file inside `root`; empty when it is missing."""
    if not _is_inside(root, path):
        return ""
    try:
        with path.open("rb") as stream:
            end = stream.seek(0, os.SEEK_END)
            stream.seek(max(end - limit, 0) if keep == "tail" else 0)
            return stream.read(limit).decode("utf-8", errors="replace")
    except OSError:
        return ""


def _task(task_id: str, tasks: Sequence[Mapping[str, Any]], overrides: Mapping[str, Any]) -> Task:
    raw = overrides.get("task") or next((entry for entry in tasks if str(entry["id"]) == task_id), None)
    if not isinstance(raw, Mapping):
        raise UnknownTaskError(
            f"task {task_id!r} is not in the tasks file or the input file; add it or pass --input"
        )
    return Task.from_mapping(raw, task_id)


def _read_workspace(
    workspace: Path, settings: Settings, git: Git, known_sha: str = ""
) -> WorkspaceState | None:
    """Files changed in a workspace (working tree and commits since the base), minus the denied ones."""
    ref, sha = _base_ref(workspace, settings, git) if workspace.is_dir() else ("", "")
    names = _changed_files(workspace, git, ref)
    if names is None:
        return None
    stat = (git(workspace, ("diff", "--stat", f"{ref}...HEAD")) or "").strip().splitlines() if ref else []
    return WorkspaceState(
        base_sha=known_sha or sha,
        base_ref=ref,
        last_commit=(git(workspace, ("log", "-1", "--format=%h %s")) or "?").strip(),
        diff_summary=stat[-1] if stat else "",
        touched=tuple(name for name in names if not is_denied(name, settings.denied_paths)),
        denied=tuple(name for name in names if is_denied(name, settings.denied_paths)),
    )


def _changed_files(workspace: Path, git: Git, ref: str) -> tuple[str, ...] | None:
    """Sorted paths changed in the working tree and, when `ref` is known, committed since it."""
    status = git(workspace, ("status", "--porcelain", "-uall")) if workspace.is_dir() else None
    if status is None:
        return None
    changed = {line[3:].split(" -> ")[-1].strip('"') for line in status.splitlines() if len(line) > 3}
    if ref:
        changed.update((git(workspace, ("diff", "--name-only", f"{ref}...HEAD")) or "").split("\n"))
    return tuple(sorted(name for name in changed if name))


def _area_files(workspace: Path, areas: Sequence[str], settings: Settings, git: Git) -> tuple[str, ...]:
    """Tracked files in the areas of a task; none when the areas already name them or there are too many to list."""
    if not areas or not workspace.is_dir():
        return ()
    found = git(workspace, ("ls-files", "--", *(f":(glob){area}" for area in areas))) or ""
    names = [name for name in found.splitlines() if not is_denied(name, settings.denied_paths)]
    return tuple(names) if len(names) <= _MOST_AREA_FILES and not set(names) <= set(areas) else ()


def _base_ref(workspace: Path, settings: Settings, git: Git) -> tuple[str, str]:
    """The first configured base ref that exists, with its commit; empty when none does."""
    for ref in settings.base_refs:
        sha = git(workspace, ("rev-parse", "--verify", "-q", ref))
        if sha:
            return ref, sha.strip()
    return "", ""


def _targets(names: Any, workspace: Path, settings: Settings) -> tuple[TargetFile, ...]:
    root = workspace.resolve()
    targets = []
    for name in names or ():
        path = (root / str(name)).resolve()
        if root not in path.parents or _denied_target(str(name), path.relative_to(root), settings):
            targets.append(TargetFile(str(name), None, "denied_path"))
        elif path.is_file():
            targets.append(TargetFile(str(name), _read(root, path, settings.max_read_bytes, "head"), None))
        else:
            targets.append(TargetFile(str(name), None, "missing"))
    return tuple(targets)


def _denied_target(name: str, real: Path, settings: Settings) -> bool:
    """A target is denied by the name it was given and by the file it really is, so a link cannot launder it."""
    return is_denied(name, settings.denied_paths) or is_denied(str(real), settings.denied_paths)


def _logs(raw: Any) -> tuple[LogTail, ...]:
    return tuple(
        LogTail(str(item.get("name", "log")), str(item.get("exit_code", "?")), str(item.get("text", "")))
        for item in raw or ()
        if isinstance(item, Mapping)
    )
