"""A scripted agent: reads its prompt, does one written session of work and ends as the script says.

Use: fake_agent.py SESSION.json < prompt. A session is {"files": {path: text}, "end": "answer" or "crash"}. Files
are written in the current directory; a crash leaves them without a commit and gives no answer.
"""

import json
import os
import signal
import subprocess
import sys
from pathlib import Path


def main() -> None:
    session = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    if "READY|BLOCKED" not in sys.stdin.buffer.read().decode("utf-8"):
        sys.exit("the prompt does not ask for a builder verdict")
    for name, text in session["files"].items():
        path = Path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    if session["end"] == "crash":
        # Windows has no SIGKILL: there SIGTERM ends a process at once.
        os.kill(os.getpid(), getattr(signal, "SIGKILL", signal.SIGTERM))
    subprocess.run(["git", "add", "--all"], check=True)
    subprocess.run(["git", "commit", "-q", "-m", "session"], check=True)
    proof = {"criterion": "the change works", "evidence": "tests pass"}
    print("Done.", json.dumps({"verdict": "READY", "summary": "Built.", "criteria_met": [proof]}))


if __name__ == "__main__":
    main()
