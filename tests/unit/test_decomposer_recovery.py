"""Check interrupted registration of a plan without allowing an id to change meaning."""

import sys
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path

from astronous.common.errors import StateError
from astronous.common.files import read_json
from astronous.planning.decomposer import build_settings
from astronous.planning.decomposer.model import Decision
from astronous.planning.decomposer.store import save_decision
from tests.support.recovery import crash_each, together

PLAN = Decision("one", "2030-01-01", "Split work", "split", "two parts", "parent", ("a", "b"))


class PlanRecoveryTest(unittest.TestCase):
    def test_registry_cannot_overwrite_the_plan(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            plans = Path(directory) / "plans"
            settings = build_settings({"plans_dir": str(plans), "registry_file": str(plans / "one.yaml")})
            with self.assertRaises(StateError):
                save_decision(PLAN, settings)
            self.assertFalse((plans / "one.yaml").exists())

    def test_registry_cannot_use_the_plan_directory_as_a_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "plans")
            settings = build_settings({"plans_dir": path, "registry_file": path})
            with self.assertRaises(StateError):
                save_decision(PLAN, settings)
            self.assertFalse(Path(path).exists())

    @unittest.skipIf(sys.platform == "win32", "crash_each uses os.fork")
    def test_interrupted_plan_can_finish_its_missing_registry_entry(self) -> None:
        def save(root: Path, decision: Decision = PLAN) -> Path:
            settings = build_settings(
                {"plans_dir": str(root / "plans"), "registry_file": str(root / "parents.json")}
            )
            return save_decision(decision, settings)

        def restart(root: Path) -> None:
            registry = root / "parents.json"
            if not registry.exists():
                save(root)
            self.assertEqual(
                read_json(registry),
                {"parent": {"replaced_by": ["a", "b"], "at": PLAN.created_at, "plan": PLAN.id}},
            )
            with self.assertRaises(StateError):
                save(root, replace(PLAN, summary="different"))
            self.assertEqual(len(list((root / "plans").glob("*.yaml"))), 1)

        crash_each(save, restart)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            other = replace(PLAN, id="two", parent="another")
            together(lambda: save(root), lambda: save(root, other))
            self.assertEqual(set(read_json(root / "parents.json")), {"parent", "another"})

    def test_missing_registry_entry_can_be_recovered_and_concurrent_saves_keep_both(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            settings = build_settings(
                {"plans_dir": str(root / "plans"), "registry_file": str(root / "parents.json")}
            )
            save_decision(PLAN, settings)
            (root / "parents.json").unlink()
            save_decision(PLAN, settings)
            self.assertEqual(
                read_json(root / "parents.json"),
                {"parent": {"replaced_by": ["a", "b"], "at": PLAN.created_at, "plan": PLAN.id}},
            )
            with self.assertRaises(StateError):
                save_decision(replace(PLAN, summary="different"), settings)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            settings = build_settings(
                {"plans_dir": str(root / "plans"), "registry_file": str(root / "parents.json")}
            )
            other = replace(PLAN, id="two", parent="another")
            errors: list[BaseException] = []

            def run(decision: Decision) -> None:
                try:
                    save_decision(decision, settings)
                except BaseException as error:
                    errors.append(error)

            threads = [
                threading.Thread(target=run, args=(PLAN,)),
                threading.Thread(target=run, args=(other,)),
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertEqual([], errors)
            self.assertEqual(set(read_json(root / "parents.json")), {"parent", "another"})
