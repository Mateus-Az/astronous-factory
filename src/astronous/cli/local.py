"""Commands that need no running coordinator: they prepare, check, simulate or start the processes."""

import signal
import threading
from pathlib import Path
from types import FrameType

from astronous.cli.context import Answer, Context
from astronous.cli.scaffold import create_home
from astronous.cli.simulation import run_simulation
from astronous.config import Loaded, load
from astronous.config.sections import ANY_ADDRESS

DEFAULT_URL = "http://127.0.0.1:7410"


def init(context: Context) -> Answer:
    created = [str(path) for path in create_home(context.home)]
    lines = [f"created {path}" for path in created] or [f"nothing to do: {context.home} is complete"]
    lines.append("next: run `astronous add PROJECT_FOLDER`, then `astronous validate`")
    return Answer({"created": created}, "\n".join(lines))


def validate(context: Context) -> Answer:
    path: Path = context.options.file or context.configuration_file
    loaded = load(path)
    configuration = loaded.configuration
    counts = {
        section: len(getattr(configuration, section))
        for section in ("projects", "providers", "accounts", "machines", "gates", "flows")
    }
    # A project with several repositories is written once, and is counted as it is written.
    counts["projects"] = len({item.group or item.name for item in configuration.projects.values()})
    summary = ", ".join(f"{count} {section}" for section, count in counts.items())
    text = "\n".join([*_warnings(loaded), f"{path} is valid: {summary}"])
    return Answer({"valid": True, "warnings": list(loaded.warnings), **counts}, text)


def simulate(context: Context) -> Answer:
    options = context.options
    configuration = load(context.configuration_file).configuration
    return run_simulation(configuration, options.project, options.requests, options.fail)


def start(context: Context) -> Answer:
    # Imported here, so that a command that only talks to the coordinator does not load all of it.
    from astronous.coordinator.service import serve

    loaded = load(context.configuration_file)
    factory = loaded.configuration.factory
    print(
        "\n".join([*_warnings(loaded), f"coordinator on {factory.host}:{factory.port}; interrupt to stop"]),
        flush=True,
    )
    serve(loaded, context.home, _stop_on_signal())
    return Answer({"stopped": True}, "coordinator stopped; agents go on until their lease ends")


def worker(context: Context) -> Answer:
    from astronous.worker.service import WorkerSettings, run

    options = context.options
    secret = options.secret or context.home / "secrets" / "worker"
    url = options.url or _coordinator_url(context.configuration_file)
    print(f"worker {options.machine} of {url}; interrupt to stop", flush=True)
    run(WorkerSettings(options.machine, url, secret, context.home), _stop_on_signal())
    return Answer({"stopped": True}, "worker stopped")


def _coordinator_url(configuration_file: Path) -> str:
    """Return the address this home declares. A machine that only runs a worker has no configuration file."""
    if not configuration_file.exists():
        return DEFAULT_URL
    factory = load(configuration_file).configuration.factory
    return f"http://{'127.0.0.1' if factory.host == ANY_ADDRESS else factory.host}:{factory.port}"


def _warnings(loaded: Loaded) -> list[str]:
    return [f"warning: {warning}" for warning in loaded.warnings]


def _stop_on_signal() -> threading.Event:
    """Return an event that a first interrupt sets, so that the process can finish what it is writing."""
    stop = threading.Event()

    def request_stop(_signal: int, _frame: FrameType | None) -> None:
        stop.set()

    # Windows never delivers SIGTERM; Ctrl+Break arrives there as a signal of its own.
    for name in ("SIGTERM", "SIGINT", "SIGBREAK"):
        if number := getattr(signal, name, None):
            signal.signal(number, request_stop)
    return stop
