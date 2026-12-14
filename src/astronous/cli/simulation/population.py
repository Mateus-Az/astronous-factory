"""The pretend requests and batches: where each one is, its work and who belongs to which batch. Knows no fact."""

from collections.abc import Iterable, Mapping
from dataclasses import replace

from astronous.config.model import Project
from astronous.engine.actions import Action
from astronous.engine.facts import JsonValue
from astronous.engine.flow import WATCHING, Flow
from astronous.engine.orders import Job
from astronous.engine.subjects import Subject, Work, WorkStatus


class Population:
    def __init__(self, flow: Flow, project: Project, count: int, now: float) -> None:
        self._flow = flow
        self._project = project
        self._members: dict[str, tuple[str, ...]] = {}
        self._subjects: dict[str, Subject] = {}
        profiles = sorted(project.profiles) or ["default"]
        for number in range(1, count + 1):
            # An area each: two requests that share one wait for each other, which says nothing about the capacity.
            self._add(
                "request", f"r-{number}", now, profiles[(number - 1) % len(profiles)], (f"area-{number}",)
            )
        if "repository" in flow.subjects:
            watched = Subject("repository", project.name, WATCHING, since=now)
            self._subjects[watched.key] = watched

    def __getitem__(self, key: str) -> Subject:
        return self._subjects[key]

    def all(self) -> tuple[Subject, ...]:
        return tuple(self._subjects.values())

    def open(self) -> tuple[Subject, ...]:
        return tuple(item for item in self._subjects.values() if not self._flow.stage(item).ended)

    def members(self, batch: str) -> tuple[str, ...]:
        """Return the keys of the requests of a batch."""
        return self._members.get(batch, ())

    def ready_for_batch(self) -> tuple[str, ...]:
        """Return the requests that go together: all that wait, because one batch is open at a time."""
        if any(item.kind == "batch" for item in self.open()):
            return ()
        return tuple(item.id for item in self.all() if (item.kind, item.stage) == ("request", "batch"))

    def create_batch(self, now: float) -> None:
        members = tuple(f"request/{name}" for name in self.ready_for_batch())
        name = f"b-{len(self._members) + 1}"
        self._members[f"batch/{name}"] = members
        self._add("batch", name, now, "default")

    def change(self, key: str, **values: str | int | frozenset[str]) -> Subject:
        self._subjects[key] = replace(self._subjects[key], **values)  # type: ignore[arg-type]
        return self._subjects[key]

    def move(self, action: Action, now: float) -> None:
        """Move a subject, and the members of a batch to where the action sends them."""
        self._enter(action.subject, action.to, now)
        returned = {f"request/{name}" for name in _texts(action.arguments.get("returned"))}
        for member in self.members(action.subject):
            target = action.arguments.get("returned_to" if member in returned else "members_to")
            if target:
                self._enter(member, str(target), now)

    def open_work(self, action: Action) -> None:
        job, number = Job.parse(action.subject, action.key)
        offer = action.arguments.get("offer")
        place = str(offer["id"]) if isinstance(offer, Mapping) else ""
        subject = self._subjects[action.subject]
        work = Work(action.key, job.slot, job.entry, job.basis, number, offer=place, has_started=True)
        self._subjects[subject.key] = replace(subject, work=(*subject.work, work))

    def close_work(self, subject_key: str, work_key: str, now: float) -> None:
        subject = self._subjects[subject_key]
        work = tuple(
            replace(item, status=WorkStatus.FINISHED, ended_at=now) if item.key == work_key else item
            for item in subject.work
        )
        self._subjects[subject_key] = replace(subject, work=work)

    def _add(self, kind: str, name: str, now: float, profile: str, areas: tuple[str, ...] = ()) -> None:
        subject = Subject(
            kind,
            name,
            self._flow.subjects[kind].initial,
            since=now,
            profile=f"{self._project.name}/{profile}",
            repository=self._project.name,
            areas=areas,
        )
        self._subjects[subject.key] = subject

    def _enter(self, key: str, stage: str, now: float) -> None:
        subject = self._subjects[key]
        if subject.stage == stage:
            return
        rework = self._flow.subjects[subject.kind].rework
        self._subjects[key] = replace(
            subject,
            stage=stage,
            entry=subject.entry + 1,
            since=now,
            moves=subject.moves + 1,
            reworks=subject.reworks + (stage == rework),
            round=subject.round + (subject.stage == rework),
        )


def _texts(value: JsonValue) -> Iterable[str]:
    return (str(item) for item in value) if isinstance(value, list | tuple) else ()
