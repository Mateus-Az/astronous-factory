"""The real coordinator in a process of its own, with a stopwatch around its decision cycle.

`python -m tests.load.serve HOME CYCLES [PROFILE]` writes one line per cycle to CYCLES: when it began, how many subjects
it looked at and how long it took. With PROFILE it also writes where the time of the cycles went.
"""

import cProfile
import signal
import sys
import threading
import time
from pathlib import Path
from unittest import mock

from astronous.config import load
from astronous.coordinator import service
from astronous.coordinator.cycle import Cycles


def main(home: Path, cycles: Path, profile: Path | None) -> None:
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    profiler = cProfile.Profile() if profile else None
    with cycles.open("w", encoding="ascii", buffering=1) as lines:

        class MeasuredCycles(Cycles):
            def run(self) -> int:
                at, begun = time.time(), time.perf_counter()
                looked_at = profiler.runcall(super().run) if profiler else super().run()
                if looked_at:
                    lines.write(f"{at:.3f} {looked_at} {time.perf_counter() - begun:.6f}\n")
                return looked_at

        with mock.patch.object(service, "Cycles", MeasuredCycles):
            service.serve(load(home / "astronous.yaml"), home, stop)
    if profiler and profile:
        profiler.dump_stats(profile)


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]) if len(sys.argv) > 3 else None)
