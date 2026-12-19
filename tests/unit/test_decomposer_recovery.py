"""Check interrupted registration of a plan without allowing an id to change meaning."""

import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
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

    @unittest.skipIf(sys.platform == "win32", "reason: crash_each uses os.fork")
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

    def test_a_saved_plan_gets_its_missing_registry_entry_and_two_threads_keep_both(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            registry = Path(directory) / "parents.json"
            settings = build_settings(
                {"plans_dir": str(Path(directory) / "plans"), "registry_file": str(registry)}
            )
            save_decision(PLAN, settings)
            registry.unlink()
            save_decision(PLAN, settings)
            self.assertEqual({"parent"}, set(read_json(registry)))
            with self.assertRaises(StateError):
                save_decision(replace(PLAN, summary="different"), settings)
            others = [replace(PLAN, id=f"plan-{n}", parent=f"parent-{n}") for n in range(2)]
            with ThreadPoolExecutor() as pool:
                list(pool.map(lambda plan: save_decision(plan, settings), others))
            self.assertEqual({"parent", "parent-0", "parent-1"}, set(read_json(registry)))
