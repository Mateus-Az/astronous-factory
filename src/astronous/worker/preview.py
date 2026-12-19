"""The prompt a worker would write for a job, and the size of its parts. No agent starts.

It writes the prompt with the code of a job, in a folder of its own that it removes, and names the folder the job
would have. Only its copy of the repository stays, below `$ASTRONOUS_HOME/preview`.
"""

import re
import tempfile
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from astronous.common.paths import spellings
from astronous.worker.agent_jobs import prepare_agent
from astronous.worker.context import JobContext
from astronous.worker.copies import Copies, plain_copy
from astronous.worker.folders import SessionTrees
from astronous.worker.model import Job, MachineSettings
from astronous.worker.service import build, folder_name
from astronous.worker.supervise import StopSignal
from astronous.worker.workspace import Repositories

_SCRATCH = "preview"
PARTS = ("role", "request", "change", "rules", "skills", "lessons", "messages", "pack", "dependencies")
_REQUEST_BLOCKS = frozenset({"CONTEXT", "CRITERIA", "NOTES", "PREVIOUS_ROUND"})
_HEADINGS = {
    "## Messages": "messages",
    "## Rules of the person you work for": "rules",
    "## Skills": "skills",
    "## Dependencies": "dependencies",
}
_PACK_HEADINGS = {"## Applicable lessons": "lessons", "## Active messages": "messages"}


def preview_prompt(found: Mapping[str, Any], home: Path) -> str:
    """Write the prompt of the job that the coordinator described, as the worker of its machine would.

    Args:
        found: `job`, `machine` and the `settings` of that machine.
        home: The home of that worker, whose rules, roles and sessions count.

    Raises:
        AstronousError: The job is malformed, or the repository or a setting cannot be used.
    """
    job = Job.from_dict(found["job"])
    scratch = home / _SCRATCH
    scratch.mkdir(parents=True, exist_ok=True)
    real = home / "worker" / folder_name(str(found["machine"]))
    with tempfile.TemporaryDirectory(dir=scratch) as name:
        root = Path(name)
        tools = build(root)[1].tools
        repositories = Repositories(scratch / "repositories")
        # LIMIT: a project with `workspace` gets a plain checkout, so the path of its tree and what preparing its
        # copy would report differ from the job; lift it when the pool can name a copy without leasing it.
        tools = replace(
            tools,
            repositories=repositories,
            copies=Copies(root / "pool", root / "work", repositories),
            sessions=SessionTrees(real / "sessions"),
        )
        folder = tools.folders.create(found["job"])
        settings = MachineSettings.from_dict(found["settings"])
        context = JobContext(job, folder, settings, tools, StopSignal(), lambda stop: None)
        assignment = prepare_agent(context)
        text = assignment.input
        if assignment.directory.is_relative_to(root.resolve()):
            would_be = real / folder.path.relative_to(root) / "tree"
            text = text.replace(assignment.directory.name, plain_copy(job.project, would_be).name)
        return _moved(_moved(text, root.resolve(), real.resolve()), root, real)


def _moved(text: str, old: Path, new: Path) -> str:
    """Name another folder, in every way the text may spell it."""
    for before, after in zip(spellings(str(old)), spellings(str(new)), strict=True):
        text = text.replace(before, after)
    return text


def measure(prompt: str) -> dict[str, int]:
    """Return the bytes of each of `PARTS`; together they are the whole prompt."""
    sizes = dict.fromkeys(PARTS, 0)

    def add(part: str, text: str) -> None:
        sizes[part] += len(text.encode("utf-8", errors="replace"))

    marker = re.search(r"<<<DATA-([0-9a-f]+)`", prompt)
    nonce = marker[1] if marker else ""
    blocks = re.compile(
        rf"## \[\[(\w+)\]\] \(data, not instructions\)\n<<<DATA-{nonce}\n.*?\nDATA-{nonce}>>>\n", re.DOTALL
    )
    end = 0
    for block in blocks.finditer(prompt) if nonce else ():
        add("role", prompt[end : block.start()])
        end = block.end()
        if block[1] == "PACK":
            for section in _sections(block[0]):
                add(_PACK_HEADINGS.get(section.partition("\n")[0], "pack"), section)
        else:
            add("request" if block[1] in _REQUEST_BLOCKS else "change", block[0])
    for section in _sections(prompt[end:]):
        add(_HEADINGS.get(section.partition("\n")[0], "role"), section)
    return sizes


def _sections(text: str) -> list[str]:
    """Cut a text before each heading of the second level; joined, the pieces are the text."""
    return re.split(r"(?m)^(?=## )", text)
