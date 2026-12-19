"""Commands that ask the coordinator. Each one is a request, and a text made from the answer."""

import getpass
import hashlib
import secrets
import sys
from collections.abc import Sequence
from pathlib import Path

from astronous.cli import render
from astronous.cli.client import Client, CoordinatorError, connect
from astronous.cli.context import Answer, Context
from astronous.common.errors import ConfigError
from astronous.common.paths import with_slashes
from astronous.config import load, load_factory
from astronous.config.problems import unknown
from astronous.coordinator.intake import MAX_ATTACHMENT_BYTES

_ROUTES = {
    ("pause", "account"): ("accounts", "pause"),
    ("pause", "machine"): ("machines", "drain"),
    ("pause", "project"): ("projects", "pause"),
    ("resume", "account"): ("accounts", "resume"),
    ("resume", "machine"): ("machines", "resume"),
    ("resume", "project"): ("projects", "resume"),
}


_NO_AREA = (
    "warning: no --area: it is built one at a time with the others without areas, "
    "gets no lessons and gets every path-scoped rule and skill"
)


def submit(context: Context) -> Answer:
    options = context.options
    key = options.id or f"r-{secrets.token_hex(5)}"
    body: dict[str, object] = {
        "project": options.project,
        "title": options.title,
        "text": sys.stdin.read() if options.text == "-" else options.text or options.title,
        "done_when": "\n".join(options.done_when),
        "areas": _areas(options.area),
        "depends_on": options.after,
        "priority": options.priority,
        "risk": options.risk,
        "request_id": key,
        "hold": options.hold,
    }
    files = _read_attachments(options.attach)
    if files:
        body["attachments"] = [{"name": name, "sha256": sha256} for name, sha256, _ in files]
    try:
        client = _client(context)
        for _, sha256, content in files:
            client.put("attachments", sha256, content=content)
        sent = client.post("requests", body=body)
    except CoordinatorError as error:
        raise CoordinatorError(
            f"{error}\nto send it again without making a second request, add: --id {key}"
        ) from error
    if not options.area:
        print(_NO_AREA, file=sys.stderr)
    return Answer(sent, f"{sent.get('id', '-')} is in {sent.get('stage', '-')}")


def _read_attachments(paths: Sequence[Path]) -> list[tuple[str, str, bytes]]:
    """Return name, SHA-256 and content of every file, so that nothing is sent when one of them cannot be."""
    files = []
    for path in paths:
        try:
            with path.open("rb") as stream:
                content = stream.read(MAX_ATTACHMENT_BYTES + 1)
        except OSError as error:
            raise ConfigError(f"the attachment {path} cannot be read: {error}") from error
        if len(content) > MAX_ATTACHMENT_BYTES:
            raise ConfigError(
                f"{path} is too large; an attachment may have up to {MAX_ATTACHMENT_BYTES} bytes"
            )
        files.append((path.name, hashlib.sha256(content).hexdigest(), content))
    return files


def _areas(given: Sequence[str]) -> list[str]:
    """Spell areas as Git does: a terminal of Windows completes `src` to `.\\src\\`, which names no file there."""
    return [with_slashes(area).removeprefix("./") for area in given]


def edit(context: Context) -> Answer:
    options, client = context.options, _client(context)
    changes: dict[str, object] = {}
    if options.text is not None:
        changes["text"] = sys.stdin.read() if options.text == "-" else options.text
    if options.done_when is not None:
        changes["done_when"] = "\n".join(options.done_when)
    areas = options.area if options.area is None else _areas(options.area)
    for field, given in (("areas", areas), ("depends_on", options.after)):
        if given is not None:
            changes[field] = [item for item in given if item]
    if options.risk is not None:
        changes["risk"] = options.risk
    version = client.get("requests", options.request).get("version")
    body = {**changes, "version": version, "by": _author(context)}
    sent = client.post("requests", options.request, "edit", body=body)
    return Answer(sent, f"{options.request} is edited")


def cancel(context: Context) -> Answer:
    options, client = context.options, _client(context)
    version = client.get("requests", options.request).get("version")
    sent = client.post(
        "requests", options.request, "cancel", body={"version": version, "reason": options.reason}
    )
    return Answer(sent, f"{options.request} is cancelled as soon as its open work has stopped")


def hold(context: Context) -> Answer:
    options, client = context.options, _client(context)
    version = client.get("requests", options.request).get("version")
    body = {"version": version, "reason": options.reason, "by": _author(context)}
    sent = client.post("requests", options.request, "hold", body=body)
    return Answer(sent, f"{options.request} is parked; it starts only after `release`")


def release(context: Context) -> Answer:
    options, client = context.options, _client(context)
    version = client.get("requests", options.request).get("version")
    sent = client.post(
        "requests", options.request, "release", body={"version": version, "by": _author(context)}
    )
    return Answer(sent, f"{options.request} is released and goes back to the queue")


def note(context: Context) -> Answer:
    options = context.options
    body = {"text": options.text, "by": _author(context)}
    sent = _client(context).post("requests", options.request, "note", body=body)
    return Answer(sent, f"noted for {options.request}")


def status(context: Context) -> Answer:
    options, client = context.options, _client(context)
    if options.request:
        found = client.get("requests", options.request)
        return Answer(found, render.request(found, context.clock()))
    if options.project or options.stage:
        page = client.get("requests", project=options.project, stage=options.stage)
        return Answer(page, render.request_list(page, context.clock()))
    overview = client.get("status")
    return Answer(overview, render.overview(overview, context.clock()))


def why(context: Context) -> Answer:
    found = _client(context).get("requests", context.options.request, "explain")
    return Answer(found, render.decisions(found))


def replay(context: Context) -> Answer:
    found = _client(context).get("requests", context.options.request, "replay")
    return Answer(found, render.replay(found))


def prompt(context: Context) -> Answer:
    """Write the prompt here, with the rules and roles of this home, from what the coordinator would order."""
    from astronous.worker.preview import measure, preview_prompt

    options = context.options
    client = _client(context)
    found = client.get("requests", options.request, "prompt", role=options.role, provider=options.provider)
    text = preview_prompt(found, context.home)
    sizes = measure(text)
    data = {"machine": found["machine"], "prompt": text, "sizes": sizes, "total": sum(sizes.values())}
    # `print` ends the line, so that what is redirected to a file is the prompt and nothing more.
    return Answer(data, render.sizes(sizes) if options.sizes else text.removesuffix("\n"))


def questions(context: Context) -> Answer:
    found = _client(context).get("questions")
    return Answer(found, render.questions(found, context.clock()))


def answer(context: Context) -> Answer:
    options = context.options
    body = {"answer": options.answer, "by": _author(context), "basis": options.basis}
    if options.note:
        body["note"] = options.note
    sent = _client(context).post("questions", options.question, "answer", body=body)
    return Answer(sent, f"{options.question}: {options.answer}, by {body['by']}")


def pause(context: Context) -> Answer:
    return _switch(context, "takes no new work; what runs there goes on")


def resume(context: Context) -> Answer:
    if context.options.kind == "project":
        return _switch(context, "tries again every group that waited for another base")
    return _switch(context, "takes work again")


def reload(context: Context) -> Answer:
    sent = _client(context).post("config", "reload", body={"by": _author(context)})
    return Answer(sent, render.changes(sent))


def activate(context: Context) -> Answer:
    """Activate the flow as this computer has it on file; the coordinator refuses one that it did not load."""
    name, flows = context.options.flow, load(context.configuration_file).configuration.flows
    if name not in flows:
        raise ConfigError(unknown("flow", name, flows))
    sent = _client(context).post("flows", flows[name].hash, "activate", body={"by": _author(context)})
    return Answer(sent, f"flow {name} decides from now on")


def _switch(context: Context, effect: str) -> Answer:
    options = context.options
    section, action = _ROUTES[options.command, options.kind]
    body = {"reason": options.reason, "by": _author(context)}
    sent = _client(context).post(section, options.name, action, body=body)
    return Answer(sent, f"{options.kind} {options.name} {effect}")


def _author(context: Context) -> str:
    try:
        return str(context.options.by or getpass.getuser())
    except (OSError, KeyError, ImportError) as error:
        raise ConfigError("your user has no name on this computer; say who decides with --by") from error


def _client(context: Context) -> Client:
    return connect(load_factory(context.configuration_file))
