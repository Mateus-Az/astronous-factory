"""Stands in for an agent program: a separate process that reads its prompt and plays what a test wrote for it.

It knows only what a real agent knows, the prompt and its environment, plus `$SCRIPT_FOLDER`, which holds:
`plays/<request>.json`, role to list of plays, one per start of that role (the last one repeats); `signals/`, files a
play may wait for; and `starts/`, where each start leaves a record.
"""

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

Play = dict[str, Any]
WAIT_LIMIT_S = 110.0
IDENTITY = ("-c", "user.name=Scripted Agent", "-c", "user.email=agent@example.com")


def main() -> int:
    folder, prompt = Path(os.environ["SCRIPT_FOLDER"]), sys.stdin.buffer.read().decode("utf-8")
    role = _find(r"^# Role: ([\w-]+)", prompt)
    request = _find(r"^work_id: request/(\S+)$", prompt)
    account = Path(os.environ["AGENT_HOME"])
    number = _record_start(folder / "starts", request, role, account.name, prompt)
    if (account / "quota-used-up").exists():
        print("usage limit reached", file=sys.stderr)
        return 75
    plays = json.loads((folder / "plays" / f"{request}.json").read_text(encoding="utf-8"))[role]
    play = plays[min(number, len(plays)) - 1]
    if "wait_for" in play:
        _wait(folder / "signals" / play["wait_for"])
    if "exit" in play:
        return int(play["exit"])
    answer = _build(play, _find(r"^base: (\w+)$", prompt)) if role == "builder" else _review(play)
    Path(os.environ["ASTRONOUS_OUTPUT"]).write_text(json.dumps(answer), encoding="utf-8")
    return 0


def _find(pattern: str, prompt: str) -> str:
    found = re.search(pattern, prompt, re.MULTILINE)
    if not found:
        raise SystemExit(f"the prompt has no {pattern}")
    return found[1]


def _record_start(folder: Path, request: str, role: str, account: str, prompt: str) -> int:
    """Number the starts of one role of one request; creating the file is what makes two starts differ."""
    record = {"request": request, "role": role, "account": account, "pid": os.getpid(), "prompt": prompt}
    for number in range(1, 1000):
        try:
            with (folder / f"{request}.{role}.{number}.json").open("x", encoding="utf-8") as stream:
                json.dump(record, stream)
            return number
        except FileExistsError:
            continue
    raise SystemExit("this agent was started a thousand times")


def _wait(signal: Path) -> None:
    deadline = time.monotonic() + WAIT_LIMIT_S
    while not signal.exists():
        if time.monotonic() > deadline:
            raise SystemExit(f"nobody gave the signal {signal.name}")
        time.sleep(0.05)


def _build(play: Play, base: str) -> Play:
    if play.get("take_base"):
        _git(*IDENTITY, "merge", "--quiet", "--strategy-option=ours", "--no-edit", base)
    for name, change in play.get("write", {}).items():
        path = Path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        text = change if isinstance(change, str) else _replaced(path.read_text(encoding="utf-8"), change)
        path.write_text(text, encoding="utf-8", newline="\n")
    _git("add", "--all")
    if _git("status", "--porcelain"):
        _git(*IDENTITY, "commit", "--quiet", "--message", "feat: do what was asked")
    return {
        "verdict": "READY",
        "summary": "done",
        "criteria_met": [{"criterion": "the request", "evidence": "see the commit"}],
        "test_proofs": [],
        "risks": [],
        "questions": [],
    }


def _replaced(text: str, change: dict[str, str]) -> str:
    for old, new in change.items():
        if old not in text:
            raise SystemExit(f"nothing to replace: {old!r} is not in the file")
        text = text.replace(old, new)
    return text


def _review(play: Play) -> Play:
    tip = _git("rev-parse", "HEAD")
    return {"verdict": "APPROVE", "summary": "reviewed", "findings": [], "reviewed_sha": tip, **play}


def _git(*arguments: str) -> str:
    done = subprocess.run(["git", *arguments], check=True, capture_output=True, encoding="utf-8")
    return done.stdout.strip()


if __name__ == "__main__":
    sys.exit(main())
