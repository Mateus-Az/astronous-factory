"""Looks for what finished requests left on this machine, on a schedule. It lists; it removes only when told to.

What may go is proved by `safety.cleanup`, which needs to know what is finished: that is written here, from the records of
the coordinator. The copies and folders of the jobs are not its matter; each worker gives back its own.
"""

import json
import logging
import sqlite3
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any

from astronous.common.files import write_json
from astronous.coordinator.repeat import repeat
from astronous.coordinator.rows import BATCH, REQUEST
from astronous.coordinator.runtime import Runtime
from astronous.safety.cleanup import Audit, Scope, Services, Verdict, build_context, clean_up, list_candidates
from astronous.safety.cleanup.config import build_config
from astronous.safety.cleanup.probe import make_runner

_log = logging.getLogger(__name__)
_MODULE = "cleanup"


class Cleaner:
    def __init__(self, runtime: Runtime, home: Path) -> None:
        """Read the settings from `rules.cleanup`; without them nothing is looked for."""
        rules = runtime.active.configuration.rules
        self.is_wanted = _MODULE in rules
        config = build_config(rules.get(_MODULE, {}), home)
        self._config = replace(config, facts=replace(config.facts, file=config.data_dir / "facts.json"))
        self._runtime = runtime

    def run(self, stop: threading.Event) -> None:
        repeat(self.look, self._config.schedule.every_minutes * 60, stop, "the cleanup did not run")

    def look(self) -> None:
        """List what could go, or remove it when `schedule.apply` says so. The report is in `cleanup/audit.json`."""
        write_json(self._config.facts.file, self._read_facts())
        services = Services(run=make_runner(self._config.processes.remote_command))
        context = build_context(self._config, services)
        if not self._config.schedule.apply:
            audit = list_candidates(context, Scope())
            _log.info("cleanup: %s; nothing was removed, as `schedule.apply` is off", _summarize(audit))
            return
        audit, done = clean_up(context, Scope(), wide=False)
        _log.info(
            "cleanup: %s; %d removed, %d failed", _summarize(audit), len(done.removed), len(done.failed)
        )

    def _read_facts(self) -> dict[str, Any]:
        # LIMIT: every request ever made is listed; keep only those with something on the disk when they are many.
        with self._runtime.store.database.read() as connection:
            requests = connection.execute(
                "SELECT id, stage FROM subjects WHERE kind = ?", (REQUEST,)
            ).fetchall()
            batches = connection.execute(
                "SELECT id, ended, record, coalesce((SELECT value FROM facts WHERE key = id || '/git.merged'), '') "
                "= 'true' AS merged FROM subjects WHERE kind = ?",
                (BATCH,),
            ).fetchall()
        return {
            "requests": {_short(row["id"]): {"stage": row["stage"]} for row in requests},
            # One that ended without a merge holds nobody any more, so its requests speak for themselves.
            "batches": {
                _short(row["id"]): _describe(row) for row in batches if row["merged"] or not row["ended"]
            },
        }


def _describe(row: sqlite3.Row) -> dict[str, Any]:
    members = json.loads(row["record"]).get("members", [])
    return {
        "merged": bool(row["merged"]),
        "sequence": int(row["id"].rpartition("-")[2]),
        "requests": [_short(member["id"]) for member in members],
    }


def _short(subject: str) -> str:
    return subject.partition("/")[2]


def _summarize(audit: Audit) -> str:
    return (
        f"{audit.count(Verdict.SAFE)} may go ({audit.reclaimable_bytes} bytes), "
        f"{audit.count(Verdict.PROTECTED)} stay, {audit.count(Verdict.UNCERTAIN)} are in doubt"
    )
