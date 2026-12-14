"""Load proof of the coordinator: thousands of requests, a thousand simulated agents, and things that go wrong.

The coordinator is the real one, in a process of its own, with HTTP on the loopback address and SQLite on a disk. The
machines are the real worker loops; their agents are entries in a timer (`fleet`). `--real-agents` starts real worker
and agent processes instead (`processes`), and then nothing fails on purpose.

    python3 -m tests.load.simulate --folder DIR            # the full size; DIR should be on a real disk
    python3 -m tests.load.simulate --requests 500 --agents 100 --machines 4 --projects 4
    systemd-run --user --scope -p MemoryMax=2G python3 -m tests.load.simulate --real-agents 200 --requests 600
"""

import argparse
import json
import shutil
import sqlite3
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from astronous.worker.client import Address
from tests.load import measure, processes
from tests.load.behavior import Habits
from tests.load.driver import Driver
from tests.load.factory import Size, names
from tests.load.fleet import SimulatedMachine
from tests.load.jobs import World
from tests.load.truth import Remotes

FAULTS = ("lost", "ran_twice_at_once", "answered_twice", "merged_twice")
URL = "simulated://{project}"


def main() -> int:
    options = _read_options()
    folder = Path(tempfile.mkdtemp(prefix="astronous-load-", dir=options.folder))
    try:
        report = processes.run(options, folder) if options.real_agents else run(options, folder)
    finally:
        if not options.keep:
            shutil.rmtree(folder, ignore_errors=True)
    print(json.dumps(report, indent=2))
    return 1 if not report["finished"] or any(report["work"][name] for name in FAULTS) else 0


def run(options: argparse.Namespace, folder: Path) -> dict[str, Any]:
    """Run the simulated fleet and return what was measured."""
    size = Size(options.requests, options.agents, options.machines, options.projects)
    remotes = Remotes([URL.format(project=name) for name in names("project", size.projects)])
    world = World(Habits(options.seed, options.agent_seconds), remotes)
    with (
        # In memory: in a real factory every machine has a disk of its own, and here they would share one.
        tempfile.TemporaryDirectory(prefix="astronous-load-", ignore_cleanup_errors=True) as workers,
        Driver(size, folder, ["agent"], URL, options.profile) as driver,
    ):
        submitted_per_s = driver.submit_all()
        memory_with_queue = driver.gauge.memory[-1] if driver.gauge.memory else 0
        secret = (driver.home / "secrets" / "worker").read_text(encoding="ascii").strip()
        address = Address.parse(driver.url)
        machines = [
            SimulatedMachine(name, Path(workers), world, address, secret)
            for name in names("machine", size.machines)
        ]
        begun = time.monotonic()
        for machine in machines:
            machine.start()
        break_things(options, world, machines)
        finished = driver.land_all(options.patience)
        took = time.monotonic() - begun
        for machine in machines:
            machine.stop()
        return {
            "size": vars(size),
            "finished": finished,
            "seconds": round(took, 1),
            "submitted_per_s": round(submitted_per_s),
            "agents_at_once": measure.read_agents(world.witness),
            **read_coordinator(driver, memory_with_queue),
            **read_work(driver, world),
        }


def break_things(options: argparse.Namespace, world: World, machines: list[SimulatedMachine]) -> None:
    """Take the quota of one account and two machines: one for ever, one until long after its lease ended."""
    unit, gone, cut = options.agent_seconds, machines[-1], machines[-2]
    world.timer.after(2.0 * unit, lambda: world.exhausted.add("account-01"))
    world.timer.after(2.5 * unit, gone.power_off)
    world.timer.after(3.0 * unit, cut.cut)
    world.timer.after(3.0 * unit + 60.0, cut.plug_in)


def read_coordinator(driver: Driver, memory_with_queue: int) -> dict[str, Any]:
    path = driver.home / "state.db"
    stored = path.stat().st_size + path.with_name("state.db-wal").stat().st_size
    return {
        "cycle_ms": measure.read_cycles(driver.cycles),
        "coordinator": {
            "memory_mb_with_the_queue_full": round(memory_with_queue / 1e6),
            "memory_mb_most": round(max(driver.gauge.memory, default=0) / 1e6),
            "cpu_s": round(driver.gauge.cpu_s, 1),
            "database_mb": round(stored / 1e6),
        },
    }


def read_work(driver: Driver, world: World) -> dict[str, Any]:
    database = sqlite3.connect(f"file:{driver.home / 'state.db'}?mode=ro", uri=True)
    return {
        "hand_out_ms": measure.read_hand_outs(database),
        "empty_place_ms": measure.read_refills(database, world.witness),
        "work": measure.check_work(database, driver.requests, world.witness, world.remotes),
    }


def _read_options() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--requests", type=int, default=10_000)
    parser.add_argument("--agents", type=int, default=1_000)
    parser.add_argument("--machines", type=int, default=20)
    parser.add_argument("--projects", type=int, default=20)
    parser.add_argument("--agent-seconds", type=float, default=30.0, help="mean time of a builder")
    parser.add_argument("--real-agents", type=int, default=0, help="start this many real processes at once")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--patience", type=float, default=1800.0, help="seconds until the run is given up")
    parser.add_argument("--folder", type=Path, help="where the database goes; a folder on a real disk")
    parser.add_argument("--keep", action="store_true", help="leave the folder of the coordinator")
    parser.add_argument("--profile", type=Path, help="write where the time of the cycles went (slows them)")
    return parser.parse_args()


if __name__ == "__main__":
    sys.exit(main())
