"""A run with real worker processes, real Git and up to 200 real agent processes. The agent is a light shell script.

Run it under a memory limit; the report says how much the whole group used, as the kernel counted it.
"""

import argparse
import os
import signal
import sqlite3
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

from tests.load import measure
from tests.load.driver import Driver
from tests.load.factory import Size, names

AGENTS_PER_WORKER = 50
_IDENTITY = {"GIT_AUTHOR_NAME": "Agent", "GIT_AUTHOR_EMAIL": "agent@example.com"}
_IDENTITY |= {name.replace("AUTHOR", "COMMITTER"): value for name, value in _IDENTITY.items()}
_AGENT = """
prompt=$(cat)
role=$(printf %s "$prompt" | sed -n 's/^# Role: \\([a-z]*\\).*/\\1/p')
work=$(printf %s "$prompt" | sed -n 's/^work_id: //p')
echo "begin $(date +%s.%N) $work/$role" >>"$LOG/$$"
case "$role" in
builder)
    sleep "$SECONDS_OF_WORK"
    echo "$$" >"change-$$.txt"
    git add . && git commit --quiet --message "feat: change one thing"
    proof='[{"criterion": "it changed", "evidence": "the commit"}]'
    printf '{"verdict": "READY", "summary": "done", "criteria_met": %s}' "$proof" >"$ASTRONOUS_OUTPUT" ;;
*)
    sleep 3
    printf '{"verdict": "APPROVE", "summary": "read", "findings": [], "reviewed_sha": "%s"}' \\
        "$(git rev-parse HEAD)" >"$ASTRONOUS_OUTPUT" ;;
esac
echo "end $(date +%s.%N) $work/$role" >>"$LOG/$$"
"""


def run(options: argparse.Namespace, folder: Path) -> dict[str, Any]:
    """Run real processes until every request is merged, and return what was measured."""
    workers = -(-options.real_agents // AGENTS_PER_WORKER)
    size = Size(options.requests, options.real_agents, workers, projects=workers)
    remotes, log = folder / "remotes", folder / "log"
    log.mkdir(parents=True)
    for name in names("project", size.projects):
        _create_remote(folder / "source", remotes / name)
    script = folder / "agent.sh"
    script.write_text(_AGENT, encoding="utf-8")
    environment = {"LOG": str(log), "SECONDS_OF_WORK": f"{options.agent_seconds:g}", **_IDENTITY}
    with Driver(
        size, folder, ["sh", str(script)], f"{remotes}/{{project}}", environment=environment
    ) as driver:
        driver.submit_all()
        begun = time.monotonic()
        started = [_start_worker(driver, folder, name) for name in names("machine", workers)]
        try:
            finished = driver.land_all(options.patience)
            took = time.monotonic() - begun
            memory = [_resident(worker.pid) for worker in started]
        finally:
            for worker in started:
                worker.send_signal(signal.SIGTERM)
            for worker in started:
                worker.wait(30)
        agents = _count_agents(log)
        return {
            "size": vars(size),
            "finished": finished,
            "seconds": round(took, 1),
            "agents": agents,
            "cycle_ms": measure.read_cycles(driver.cycles),
            "coordinator_mb_most": round(max(driver.gauge.memory, default=0) / 1e6),
            "worker_mb": [round(amount / 1e6) for amount in memory],
            "group": _read_group(),
            "work": _check_work(driver, remotes, agents),
        }


def _create_remote(source: Path, remote: Path) -> None:
    git = ("git", "-c", "init.defaultBranch=main")
    if not source.exists():
        subprocess.run([*git, "init", "--quiet", str(source)], check=True)
        (source / "README").write_text("A project.\n", encoding="utf-8")
        subprocess.run([*git, "-C", str(source), "add", "."], check=True)
        command = [*git, "-C", str(source), "commit", "--quiet", "--message", "chore: start"]
        subprocess.run(command, check=True, env={**os.environ, **_IDENTITY})
    subprocess.run([*git, "clone", "--quiet", "--bare", str(source), str(remote)], check=True)


def _start_worker(driver: Driver, folder: Path, name: str) -> subprocess.Popen[bytes]:
    command = [sys.executable, "-m", "astronous.cli", "worker", name, "--url", driver.url]
    environment = {**os.environ, "ASTRONOUS_HOME": str(driver.home)}
    with (folder / f"{name}.log").open("wb") as log:
        return subprocess.Popen(command, env=environment, stdout=log, stderr=log)


def _count_agents(log: Path) -> dict[str, int]:
    """Count the agent processes from what each one wrote when it began and when it ended."""
    lines = [line.split() for path in log.iterdir() for line in path.read_text(encoding="ascii").splitlines()]
    running: Counter[str] = Counter()
    most = repeated = 0
    for _, event, work in sorted((float(at), event, work) for event, at, work in lines):
        running[work] += 1 if event == "begin" else -1
        repeated += event == "begin" and running[work] > 1
        most = max(most, running.total())
    return {
        "most": most,
        "processes": sum(event == "begin" for event, _, _ in lines),
        "ran_twice_at_once": repeated,
    }


def _resident(pid: int) -> int:
    return int(Path(f"/proc/{pid}/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE")


def _read_group() -> dict[str, Any]:
    """Return what the kernel says about the control group of this run."""
    place = Path("/proc/self/cgroup").read_text().strip().rpartition(":")[2]
    group = Path("/sys/fs/cgroup", place.lstrip("/"))
    ended = dict(line.split() for line in (group / "memory.events").read_text().splitlines())
    return {
        "memory_limit": (group / "memory.max").read_text().strip(),
        "memory_mb_most": round(int((group / "memory.peak").read_text()) / 1e6),
        "processes_ended_by_the_limit": int(ended["oom_kill"]),
    }


def _check_work(driver: Driver, remotes: Path, agents: dict[str, int]) -> dict[str, Any]:
    """Compare the coordinator with the remotes: every request once, by the commits that are on the target branch."""
    database = sqlite3.connect(f"file:{driver.home / 'state.db'}?mode=ro", uri=True)
    rows = database.execute(
        "SELECT id, project, stage, commit_id FROM subjects WHERE kind = 'request'"
    ).fetchall()
    on_main = {
        project: set(_git(remotes / project, "rev-list", "main").split())
        for project in {project for _, project, _, _ in rows}
    }
    lost = [key for key, project, stage, commit in rows if stage != "main" or commit not in on_main[project]]
    changes = ("rev-list", "--count", "--no-merges", "--grep=change one thing", "main")
    landed = sum(int(_git(remotes / project, *changes)) for project in on_main)
    query = (
        "SELECT kind = 'merge', subject || slot || entry || basis FROM jobs WHERE status = 'finished' AND spec <> '' "
        "AND kind IN ('start_agent', 'run', 'merge')"
    )
    again = [is_merge for (is_merge, _), count in Counter(database.execute(query)).items() if count > 1]
    return {
        "requests": len(driver.requests),
        "lost": len(driver.requests) - len(rows) + len(lost),
        "answered_twice": again.count(0),
        # Harmless: a merge that was not proved within `retry_first` is ordered again and finds its commit there.
        "merge_ordered_again": again.count(1),
        "merged_twice": max(landed - len(rows), 0),
        "ran_twice_at_once": agents["ran_twice_at_once"],
        "causes": dict(database.execute("SELECT cause, count(*) FROM jobs WHERE spec <> '' GROUP BY cause")),
    }


def _git(folder: Path, *arguments: str) -> str:
    command = ["git", "-C", str(folder), *arguments]
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout
