"""Reads what a run left: the stopwatch, the database and the witness. Judges nothing but lost and repeated work."""

import os
import sqlite3
import threading
import time
from collections import Counter
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from tests.load.truth import Remotes, Witness

_PAGE, _TICK = os.sysconf("SC_PAGE_SIZE"), os.sysconf("SC_CLK_TCK")


def percentile(values: Iterable[float], part: float) -> float:
    ordered = sorted(values)
    return ordered[min(int(len(ordered) * part), len(ordered) - 1)] if ordered else 0.0


def in_ms(values: Sequence[float]) -> dict[str, float]:
    found = {f"p{int(part * 100)}": percentile(values, part) for part in (0.5, 0.95, 0.99)}
    found["worst"] = max(values, default=0.0)
    return {**{name: round(value * 1000, 1) for name, value in found.items()}, "count": len(values)}


class Gauge:
    """Follows the memory and the processor time of one process, once per second."""

    def __init__(self, pid: int) -> None:
        self._folder = Path("/proc", str(pid))
        self.memory: list[int] = []
        self.cpu_s = 0.0
        self._stop = threading.Event()
        threading.Thread(target=self._follow, name="gauge", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _follow(self) -> None:
        while not self._stop.wait(1.0):
            try:
                self.memory.append(int((self._folder / "statm").read_text().split()[1]) * _PAGE)
                fields = (self._folder / "stat").read_text().rpartition(")")[2].split()
                self.cpu_s = (int(fields[11]) + int(fields[12])) / _TICK
            except OSError:
                return


def read_cycles(path: Path) -> dict[str, Any]:
    rows = [tuple(map(float, line.split())) for line in path.read_text(encoding="ascii").splitlines()]
    return {
        "all": in_ms([took for _, _, took in rows]),
        "full": in_ms([took for _, looked_at, took in rows if looked_at >= 500]),
        "subjects": int(sum(looked_at for _, looked_at, _ in rows)),
        "busy_s": round(sum(took for *_, took in rows), 1),
    }


def read_hand_outs(database: sqlite3.Connection) -> dict[str, Any]:
    """Time from the order of a job to the moment a machine held it."""
    rows = database.execute("SELECT kind, started_at - created_at FROM jobs WHERE started_at > 0").fetchall()
    agents = [wait for kind, wait in rows if kind == "start_agent"]
    others = [wait for kind, wait in rows if kind in ("run", "merge")]
    return {"agents": in_ms(agents), "commands": in_ms(others)}


def read_refills(database: sqlite3.Connection, witness: Witness) -> dict[str, float]:
    """Time a place of an agent stayed empty, while there still was work that could take it."""
    query = (
        "SELECT max(started_at) FROM jobs WHERE kind = 'start_agent' AND slot LIKE '%builder%' AND entry <= 2"
    )
    last = database.execute(query).fetchone()[0] or 0.0
    return in_ms([empty_for for at, empty_for in witness.refills if at < last - 1.0])


def check_work(
    database: sqlite3.Connection, names: Sequence[str], witness: Witness, remotes: Remotes
) -> dict[str, Any]:
    """Compare what the coordinator says with what happened."""
    stages = dict(database.execute("SELECT id, stage FROM subjects WHERE kind = 'request'").fetchall())
    landed = remotes.landed()
    keys = [f"request/{name}" for name in names]
    lost = [key for key in keys if stages.get(key) != "main" or not landed[key]]
    answered = database.execute(
        "SELECT subject || '/' || slot || '/' || entry || '/' || basis FROM jobs WHERE status = 'finished' AND spec <> '' "
        "AND kind IN ('start_agent', 'run', 'merge')"
    ).fetchall()
    twice = [work for (work,), count in Counter(answered).items() if count > 1]
    return {
        "requests": len(names),
        "stages": dict(Counter(stages.values())),
        "lost": len(lost),
        "lost_examples": lost[:5],
        "ran_twice_at_once": len(witness.overlaps),
        "answered_twice": len(twice),
        "merged_twice": sum(count > 1 for count in landed.values()),
        "repeated_examples": [*witness.overlaps[:5], *twice[:5]],
        "attempts": witness.started,
        "agents_that_died": witness.died,
        "causes": dict(
            database.execute(
                "SELECT cause, count(*) FROM jobs WHERE spec <> '' GROUP BY cause ORDER BY 2 DESC"
            )
        ),
    }


def read_agents(witness: Witness) -> dict[str, float]:
    """Return the most agents at once, and the mean over the middle half of the run."""
    seen = witness.agents_at_once
    begun, ended = seen[0][0], seen[-1][0]
    quarter = (ended - begun) / 4
    middle = [(at, count) for at, count in seen if begun + quarter <= at <= ended - quarter]
    area = sum(count * (after - at) for (at, count), (after, _) in zip(middle, middle[1:], strict=False))
    mean = area / (middle[-1][0] - middle[0][0]) if len(middle) > 1 else 0.0
    return {"most": max(count for _, count in seen), "mean_in_the_middle": round(mean)}


def wait_until(condition: Any, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.5)
    return True
