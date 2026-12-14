"""Types the commands of docs/WALKTHROUGH.md into one shell and reads what they print.

`python -m tests.e2e.walkthrough` writes the answers of a new run into the page.
"""

import os
import re
import signal
import subprocess
import sys
import tempfile
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

import astronous
from tests.e2e.ports import free_port

PAGE = Path(__file__).parents[2] / "docs" / "WALKTHROUGH.md"
_SOURCE = Path(astronous.__file__).resolve().parents[1]
_BLOCK = re.compile(r"^```console\n(.*?)^```$", re.MULTILINE | re.DOTALL)
_MARK = "=====end of command====="
_DEFAULT_PORT = "7410"
_TIMEOUT_S = 100.0
_ANSWER = (
    'line=$(astronous questions | sed -n "s/^ *\\(astronous answer .*\\) approve|reject \\(.*\\)/\\1 approve \\2 --by owner/p")\n'
    'echo "\\$ $line"; eval "$line"'
)
"""Does what the page asks of a person: copy the printed command and choose."""


@dataclass(frozen=True)
class Step:
    command: str
    output: str

    def __str__(self) -> str:
        return f"$ {self.command}\n{self.output}"


def read_steps(text: str) -> list[Step]:
    return [step for block in _BLOCK.findall(text) for step in _split(block)]


def run(steps: list[Step]) -> list[Step]:
    """Run every command in order in a new home, and return it with what it printed."""
    with tempfile.TemporaryDirectory(prefix="astronous-walkthrough-", ignore_cleanup_errors=True) as folder:
        home, port = Path(folder).resolve(), str(free_port())
        printed = _type(home, _script(home, port, steps))
        shown = printed.replace(str(home), "/your/home").replace(port, _DEFAULT_PORT).split(f"{_MARK}\n")
    if len(shown) != len(steps) + 1:
        raise AssertionError(f"the page stopped after {len(shown) - 1} of {len(steps)} commands:\n{printed}")
    return [_answered(step, output) for step, output in zip(steps, shown, strict=False)]


def comparable(step: Step) -> str:
    """Replace what differs in every run: commits, times and lengths of time."""
    text = re.sub(r"\b[0-9a-f]{40}\b", "COMMIT", str(step))
    text = re.sub(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d", "TIME", text)
    return re.sub(r"\b\d+[smh]( \d+[smh])?\b", "AGE", text)


def rewrite(text: str, steps: list[Step]) -> str:
    left = iter(steps)
    return _BLOCK.sub(
        lambda block: "```console\n" + "".join(str(next(left)) for _ in _split(block[1])) + "```", text
    )


def _split(block: str) -> list[Step]:
    """A command starts with `$ ` and goes on to the end of its here-document, if it has one."""
    steps = []
    for part in re.split(r"^\$ ", block, flags=re.MULTILINE)[1:]:
        ends_at = part.index("\nEOF\n") + 5 if "EOF" in part.partition("\n")[0] else part.index("\n") + 1
        steps.append(Step(part[:ends_at].rstrip("\n"), part[ends_at:]))
    return steps


def _script(home: Path, port: str, steps: list[Step]) -> str:
    lines = [f'astronous() {{ "{sys.executable}" -P -m astronous.cli "$@"; }}', f"cd {home}"]
    for step in steps:
        command = _ANSWER if step.command.startswith("astronous answer") else step.command
        # The page uses the default port; a factory of this computer may be using it.
        if "astronous.yaml <<" in command:
            command = command.replace("version: 1\n", f"version: 1\nfactory: {{listen: 127.0.0.1:{port}}}\n")
        if command.startswith("astronous worker"):
            command = command.replace("machine-a", f"machine-a --url http://127.0.0.1:{port}", 1)
        lines += [command, f"echo {_MARK}"]
    return "\n".join(lines) + "\n"


def _type(home: Path, script: str) -> str:
    environment = {
        "PATH": os.environ["PATH"],
        "HOME": str(home),
        "PYTHONPATH": str(_SOURCE),
        "LANG": "C.UTF-8",
    }
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    shell = subprocess.Popen(
        ["bash"],
        env=environment,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        start_new_session=True,
    )
    try:
        return shell.communicate(script, timeout=_TIMEOUT_S)[0]
    except subprocess.TimeoutExpired as error:
        raise AssertionError(
            f"the page did not end in {_TIMEOUT_S:.0f} s; it printed:\n{error.output}"
        ) from error
    finally:
        _end_group(shell)


def _end_group(shell: subprocess.Popen[str]) -> None:
    with suppress(ProcessLookupError):
        os.killpg(shell.pid, signal.SIGKILL)
    shell.wait()


def _answered(step: Step, output: str) -> Step:
    if not step.command.startswith("astronous answer"):
        return Step(step.command, output)
    command, _, rest = output.partition("\n")
    return Step(command.removeprefix("$ "), rest)


if __name__ == "__main__":
    page = PAGE.read_text(encoding="utf-8")
    PAGE.write_text(rewrite(page, run(read_steps(page))), encoding="utf-8")
