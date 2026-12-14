"""Values of the worker: the job it received, the outcome it returns and what the coordinator said about the machine.

Parsing only. A job that does not fit is refused here, before anything runs.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from astronous.adapters import AdapterDefinition, Cause, Step, parse_definition
from astronous.common.errors import AdapterError

_COMMIT = re.compile(r"[0-9a-f]{40}([0-9a-f]{24})?")
_BRANCH = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./-]*")


@dataclass(frozen=True)
class Workspace:
    repository: str
    start_commit: str
    branch: str = ""
    expected_base: str = ""

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Workspace":
        """Read where the code is. Every value reaches Git as an argument, so option-like ones are refused."""
        workspace = cls(**{name: str(data.get(name) or "") for name in cls.__dataclass_fields__})
        if not workspace.repository or workspace.repository.startswith("-"):
            raise AdapterError(f"workspace.repository is not usable: {workspace.repository!r}")
        for name, commit in (("start_commit", workspace.start_commit), ("base", workspace.expected_base)):
            if commit and not _COMMIT.fullmatch(commit):
                raise AdapterError(f"workspace.{name} must be a full commit hash, not {commit!r}")
        if workspace.branch and not is_branch_name(workspace.branch):
            raise AdapterError(f"workspace.branch is not a safe name: {workspace.branch!r}")
        return workspace


@dataclass(frozen=True)
class Member:
    """One delivered request inside a batch."""

    id: str
    commit: str
    depends_on: tuple[str, ...] = ()


@dataclass(frozen=True)
class Job:
    key: str
    token: str
    kind: str
    project: str
    subject: str
    workspace: Workspace | None = None
    role: str = ""
    adapter: str = ""
    provider: str = ""
    step: str = ""
    """The job of the flow, such as `gate` or `builder`."""
    account: str = ""
    model: str = ""
    effort: str = ""
    session: str = ""
    input: Mapping[str, Any] = field(default_factory=dict)
    members: tuple[Member, ...] = ()
    rules: Mapping[str, Any] = field(default_factory=dict)
    """`union_files` and `unique_declarations` of the merge train."""
    steps: tuple[Step, ...] = ()
    variants: tuple[str, ...] = ()
    files: str = ""
    unavailable: tuple[int, ...] = ()
    """Exit codes of a step that say that its machine failed, and nothing about the code."""
    pool_machine: str = ""
    """The machine of the pool that the steps use, whose slot this job holds; empty without a pool."""
    ran: str = ""
    """File where the steps list the tests they ran; the required ones must be in it."""
    precheck: Mapping[str, Any] | None = None
    """`rules.precheck` for a gate; None when the factory declares none."""
    visual_check: Mapping[str, Any] | None = None
    """`rules.visual_check` for the evidence of a batch; None when the factory declares none."""
    uses: Mapping[str, float] = field(default_factory=dict)
    timeout_s: float = 0.0

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Job":
        """Read what `claim` returned: `{key, token, spec}`.

        Raises:
            AdapterError: A field is missing, malformed or unsafe.
        """
        try:
            spec = data["spec"]
            place = spec.get("workspace")
            agent = ("role", "adapter", "provider", "account", "model", "effort", "session")
            texts = (*agent, "files", "ran", "pool_machine")
            return cls(
                key=str(data["key"]),
                token=str(data["token"]),
                kind=str(spec["kind"]),
                step=str(spec.get("job") or ""),
                project=str(spec.get("project") or ""),
                subject=str(spec["subject"]),
                workspace=Workspace.from_dict(place) if place else None,
                input=dict(spec.get("input") or {}),
                members=tuple(_member(item) for item in spec.get("members") or ()),
                rules=dict(spec.get("rules") or {}),
                steps=tuple(Step(str(item["name"]), _arguments(item)) for item in spec.get("steps") or ()),
                variants=tuple(str(item) for item in spec.get("variants") or ()),
                precheck=None if spec.get("precheck") is None else dict(spec["precheck"]),
                visual_check=None if spec.get("visual_check") is None else dict(spec["visual_check"]),
                unavailable=tuple(int(code) for code in spec.get("unavailable") or ()),
                uses={str(name): float(amount) for name, amount in (spec.get("uses") or {}).items()},
                timeout_s=float(spec["timeout_s"]),
                **{name: str(spec.get(name) or "") for name in texts},
            )
        except (AttributeError, KeyError, TypeError, ValueError) as error:
            raise AdapterError(f"the job is malformed: {error!r}") from error

    @property
    def place(self) -> Workspace:
        """Return the workspace of a job that cannot work without one."""
        if self.workspace is None or not self.workspace.start_commit:
            raise AdapterError(f"a {self.kind} job needs workspace.repository and workspace.start_commit")
        return self.workspace

    @property
    def own_branch(self) -> str:
        """A branch nobody else writes: each attempt has its own token."""
        prefix = self.place.branch or f"astronous/{self.subject.rpartition('/')[2]}"
        branch = f"{prefix}/{self.token[:16]}"
        if not is_branch_name(branch):
            raise AdapterError(f"{branch!r} is not a safe branch name")
        return branch


@dataclass(frozen=True)
class Evidence:
    name: str
    variant: str
    sha256: str
    size: int


@dataclass(frozen=True)
class Outcome:
    """How one attempt ended. `finished` means that it gave an answer, even when the answer is no."""

    cause: Cause
    finished: bool = False
    exit_code: int | None = None
    commit: str = ""
    output: Mapping[str, Any] = field(default_factory=dict)
    session: str = ""
    usage: Mapping[str, Any] = field(default_factory=dict)
    evidence: tuple[Evidence, ...] = ()
    files: Mapping[str, Path] = field(default_factory=dict)
    """Content of the evidence on this machine, by hash."""
    not_before_s: float | None = None

    def to_result(self, claimed: Mapping[str, Any], duration_s: float) -> dict[str, Any]:
        """Return the result of the job that `claim` gave as `claimed`, even when that could not be read."""
        return {
            "key": str(claimed["key"]),
            "token": str(claimed["token"]),
            "status": "finished" if self.finished else "failed",
            "cause": self.cause.value,
            "exit_code": self.exit_code,
            "commit": self.commit,
            "output": dict(self.output),
            "session": self.session,
            "usage": dict(self.usage),
            "evidence": [vars(item) for item in self.evidence],
            "duration_s": round(duration_s, 3),
            "not_before_s": self.not_before_s,
        }


def answered(cause: Cause, output: Mapping[str, Any], **values: Any) -> Outcome:
    return Outcome(cause=cause, finished=True, output=output, **values)


def failed(cause: Cause, reason: str, **values: Any) -> Outcome:
    return Outcome(cause=cause, output={"reason": reason}, **values)


@dataclass(frozen=True)
class MachineSettings:
    """What `join` says about this machine. The worker has no other configuration."""

    capacity: Mapping[str, float]
    keep_free: Mapping[str, float]
    wrap: tuple[str, ...]
    sandbox: str
    """Least level of `sandbox` for everything a job runs; empty when the machine does not use it."""
    adapters: Mapping[str, AdapterDefinition]
    homes: Mapping[str, str]
    """Account to the folder where its agent keeps its login."""
    adapter_of: Mapping[str, str] = field(default_factory=dict)
    """Account to the adapter that starts its agents."""
    workspaces: Mapping[str, Any] = field(default_factory=dict)
    """Limits of the pool of copies, as written."""
    projects: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    """Projects with copies from the pool: `repository`, `base` and `workspace`."""
    context_pack: Mapping[str, Any] = field(default_factory=dict)
    """`rules.context_pack`, as written."""
    hold: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    """Resource, or `all`, to the program that says whether the owner of the machine needs it."""

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "MachineSettings":
        machine = data.get("machine") or {}
        accounts = data.get("accounts") or {}
        return cls(
            capacity=dict(machine.get("capacity") or {}),
            keep_free=dict(machine.get("keep_free") or {}),
            wrap=tuple(machine.get("wrap") or ()),
            sandbox=str(machine.get("sandbox") or ""),
            adapters={
                name: parse_definition(name, body) for name, body in (data.get("adapters") or {}).items()
            },
            homes={
                name: str(Path(body["home"]).expanduser())
                for name, body in accounts.items()
                if body.get("home")
            },
            adapter_of={name: str(body.get("adapter") or "") for name, body in accounts.items()},
            workspaces=dict(machine.get("workspaces") or {}),
            projects=dict(data.get("projects") or {}),
            context_pack=dict(data.get("context_pack") or {}),
            hold={name: tuple(command) for name, command in (machine.get("hold") or {}).items()},
        )


def is_branch_name(name: str) -> bool:
    """Accept a subset of what Git accepts, so that a name is never an option, a range or another ref."""
    parts = name.split("/")
    return bool(_BRANCH.fullmatch(name)) and not any(
        not part or part.startswith(".") or part.endswith((".", ".lock")) or ".." in part for part in parts
    )


def _arguments(item: Mapping[str, Any]) -> tuple[str, ...]:
    command = item["command"]
    if not isinstance(command, list | tuple) or not command:
        raise TypeError("the command of a step must be a list of arguments")
    return tuple(str(argument) for argument in command)


def _member(item: Mapping[str, Any]) -> Member:
    commit = str(item["commit"])
    if not _COMMIT.fullmatch(commit):
        raise ValueError(f"the commit of member {item['id']!r} is not a full hash")
    return Member(str(item["id"]), commit, tuple(str(name) for name in item.get("depends_on") or ()))
