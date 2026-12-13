"""Builds the context pack of one job from what the coordinator sent and the tree of this machine. Chooses nothing itself."""

from dataclasses import replace
from pathlib import Path
from typing import Any

from astronous.common.files import read_yaml, write_json
from astronous.planning.context_pack import PackRequest, Runtime, build_pack, build_settings
from astronous.planning.context_pack.sources import run_git
from astronous.worker.context import JobContext

_OUTPUT = "context"
_SENDER = "factory"


def pack_for(context: JobContext, tree: Path | None) -> str:
    """Return what is known about a job besides its task, which its prompt already states; empty when nothing is.

    Args:
        tree: Where the agent works, to say which files it finds and what is already changed; None when the same
            conversation or a diff already told it.

    Raises:
        ConfigError: A setting of `context_pack`, or what the coordinator sent, has the wrong form.
    """
    job, tools = context.job, context.tools
    given, name = job.input, job.subject.partition("/")[2]
    attempts = list(given.get("attempts") or ())
    source: dict[str, Any] = {
        "task": {**{key: given.get(key) for key in ("title", "text", "areas")}, "attempts": attempts},
        "base_sha": job.place.expected_base,
        "neighbors": [],
        "lessons": [lesson for lesson in given.get("lessons") or () if tree or not lesson.get("given")],
        "messages": [
            {"id": str(number), "recipient": name, "sender": _SENDER, "text": text}
            for number, text in enumerate(given.get("messages") or (), start=1)
        ],
        **({"workspace": str(tree)} if tree else {}),
    }
    sources = context.path / "context.json"
    write_json(sources, source)
    own = read_yaml(tools.home / "config" / "context_pack.yaml", {}) or {}
    settings = replace(
        build_settings({**own, **context.settings.context_pack}),
        output_dir=f"{{home}}/{_OUTPUT}",
        # A tree of the worker has no branches: what is new in it is what it adds to the commit it is built on.
        base_refs=(job.place.expected_base or job.place.start_commit,),
    )
    is_again = bool(attempts) or int(given.get("round") or 1) > 1
    request = PackRequest(name, "resume" if is_again else "build", input_path=str(sources), embedded=True)
    # Its home is the folder of the job: it goes away with the job and never mixes with another attempt.
    manifest = build_pack(request, settings, Runtime(context.path, Path.home(), tools.wall_clock(), run_git))
    if not manifest["sections"]:
        return ""
    return (context.path / _OUTPUT / f"{name}.md").read_text(encoding="utf-8").strip()
