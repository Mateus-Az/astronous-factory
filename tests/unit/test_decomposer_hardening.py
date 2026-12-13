import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from astronous.common.errors import ConfigError, StateError
from astronous.planning.decomposer import QueueTask, build_settings, decompose, load_settings, parse_request
from astronous.planning.decomposer import store as store_module
from astronous.planning.decomposer.model import MalformedRequestError
from astronous.planning.decomposer.resume import draft_continuation
from astronous.planning.decomposer.store import read_queue, save_decision
from tests.unit import test_decomposer as base


class AreaSpellingTest(unittest.TestCase):
    def assert_refused(self, areas: list[str], fragment: str) -> None:
        decision = base.run([base.make_slice("a", areas=areas)])
        self.assertEqual(decision.outcome, "refused", areas)
        self.assertTrue(any(fragment in error for error in decision.errors), decision.errors)

    def test_a_broad_area_cannot_hide_behind_another_spelling(self) -> None:
        for spelling in ("./src", "src/.", "src//", "tools/../src"):
            with self.subTest(spelling=spelling):
                self.assert_refused([spelling], "too broad")

    def test_an_area_cannot_leave_the_repository(self) -> None:
        for spelling in ("../other", "/etc", ".", "tools/../../x"):
            with self.subTest(spelling=spelling):
                self.assert_refused([spelling], "areas must be")

    def test_a_running_task_is_found_whatever_the_spelling(self) -> None:
        queue = [QueueTask(id="busy", areas=("tools//qa",), state="running")]
        for spelling in ("tools/qa", "./tools/qa/", "tools/./qa/deep"):
            with self.subTest(spelling=spelling):
                task = base.run([base.make_slice("a", areas=[spelling])], queue).tasks[0]
                self.assertEqual(task.waits_for, ("busy",))


class OddValuesTest(unittest.TestCase):
    def test_a_surface_that_is_not_a_word_is_refused_not_a_crash(self) -> None:
        decision = base.run([base.make_slice("a", surfaces=[["ui"]])])
        self.assertEqual(decision.outcome, "refused")

    def test_items_must_be_a_list(self) -> None:
        decision = base.run([base.make_slice("a", items="TRACKER-1")])
        self.assertTrue(any("items must be a list" in error for error in decision.errors), decision.errors)

    def test_numeric_tracker_items_match_the_queue_snapshot(self) -> None:
        queue = [QueueTask(id="old", items=("101",))]
        decision = base.run([base.make_slice("a", items=[101])], queue)
        self.assertEqual(decision.outcome, "accepted")
        self.assertIn("possible duplicate", decision.warnings[0])
        self.assertEqual(decision.tasks[0].items, ("101",))

    def test_numeric_keys_order_and_name_their_blockers(self) -> None:
        slices = [base.make_slice("2", after=[1]), base.make_slice("1")]
        decision = base.run(slices)
        self.assertEqual(decision.outcome, "split", decision.errors)
        self.assertEqual(decision.order, ("title-1", "title-2"))
        self.assertTrue(decision.tasks[1].text.endswith("Depends on: title-1"))

    def test_a_blocker_that_is_not_a_word_is_refused_without_expanding_it(self) -> None:
        nested: list[object] = ["x"]
        for _ in range(5):
            nested = [nested] * 8
        decision = base.run([base.make_slice("a", after=[nested])])
        self.assertTrue(any("after must" in error for error in decision.errors), decision.errors)
        self.assertLess(sum(len(error) for error in decision.errors), 2_000)

    def test_a_request_text_that_is_not_text_is_malformed(self) -> None:
        with self.assertRaises(MalformedRequestError):
            parse_request("request: [a, b]\nslices: []\n")


class DependencyLineTest(unittest.TestCase):
    def test_sentences_that_only_start_with_a_prefix_stay_in_the_text(self) -> None:
        text = "After the migration, remove the flag.\nBlocks of text longer than 80 bytes are wrapped."
        task = base.run([base.make_slice("a", text=text)]).tasks[0]
        self.assertIn("After the migration, remove the flag.", task.text)
        self.assertIn("Blocks of text longer than 80 bytes", task.text)

    def test_a_declared_dependency_with_a_colon_is_still_replaced(self) -> None:
        slices = [base.make_slice("a"), base.make_slice("b", after=["a"], text="Do it.\nAfter: a")]
        text = base.run(slices).tasks[1].text
        self.assertEqual(text.count("After"), 0)
        self.assertTrue(text.endswith("Depends on: title-a"))


class ContinuationReportTest(unittest.TestCase):
    def draft(self, report: str) -> list[dict[str, object]]:
        task = QueueTask(id="front", areas=("tools/x",))
        return draft_continuation(task, report, {"front"}, base.SETTINGS)["slices"]

    def test_a_report_with_windows_line_endings_is_read(self) -> None:
        report = "## Done\r\n- x\r\n\r\n## Remaining\r\n- Port the exporter\r\n- Add retries\r\n"
        self.assertEqual(len(self.draft(report)), 2)

    def test_numbered_items_are_separate_slices(self) -> None:
        self.assertEqual(len(self.draft("## Remaining\n1. Port the exporter\n2. Add retries\n")), 2)

    def test_an_item_that_starts_with_none_is_still_work(self) -> None:
        slices = self.draft("## Remaining\n- None of the retry paths are covered by a test\n- Nothing left\n")
        self.assertEqual(
            [entry["text"] for entry in slices], ["None of the retry paths are covered by a test"]
        )


class SaveRaceTest(unittest.TestCase):
    def test_two_writers_of_the_same_plan_cannot_both_succeed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            settings = build_settings(
                {"plans_dir": str(root / "plans"), "registry_file": str(root / "p.json")}
            )
            decision = decompose(base.make_request([base.make_slice("a")]), [], settings, base.NOW)
            real_write = store_module.write_text

            def slow_write(path: Path, text: str) -> None:
                time.sleep(0.2)
                real_write(path, text)

            outcomes: list[str] = []

            def attempt() -> None:
                try:
                    save_decision(decision, settings)
                    outcomes.append("saved")
                except StateError:
                    outcomes.append("refused")

            with mock.patch.object(store_module, "write_text", slow_write):
                threads = [threading.Thread(target=attempt) for _ in range(2)]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join()
            self.assertEqual(sorted(outcomes), ["refused", "saved"])


class ScaleTest(unittest.TestCase):
    def test_validating_many_slices_against_a_large_queue_stays_linear(self) -> None:
        queue = [QueueTask(id=f"queued-{index}", areas=(f"area/{index}",)) for index in range(20_000)]
        slices = [base.make_slice(f"s{index}", areas=[f"tools/area{index}"]) for index in range(2000)]
        started = time.perf_counter()
        decision = base.run(slices, queue)
        elapsed = time.perf_counter() - started
        self.assertEqual(decision.outcome, "split", decision.errors[:3])
        self.assertLess(elapsed, 0.4)


class ReviewDefectsTest(unittest.TestCase):
    def test_save_decision_refuses_refused_plans_and_path_escape_and_double_split_parent(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            settings = build_settings(
                {"plans_dir": str(root / "plans"), "registry_file": str(root / "parents.json")}
            )
            escaped = decompose(
                base.make_request([base.make_slice("a", id="../../escaped", criteria=[])]),
                [],
                settings,
                base.NOW,
            )
            with self.assertRaises(StateError):
                save_decision(escaped, settings)
            self.assertFalse((root / "escaped.yaml").exists())

            queue = [QueueTask(id="parent-1", state="queued")]
            first = decompose(
                base.make_request([base.make_slice("a")], parent="parent-1"), queue, settings, base.NOW
            )
            second = decompose(
                base.make_request([base.make_slice("b")], parent="parent-1"), queue, settings, base.NOW + 1
            )
            save_decision(first, settings)
            with self.assertRaises(StateError):
                save_decision(second, settings)
            self.assertEqual(len(list((root / "plans").glob("*.yaml"))), 1)

    def test_non_latin_titles_do_not_collide_on_the_same_fallback_id(self) -> None:
        slices = [
            base.make_slice("a", title="データベース追加"),
            base.make_slice("b", title="ログイン修正"),
        ]
        decision = base.run(slices)
        self.assertEqual(decision.outcome, "split", decision.errors)
        self.assertEqual(len(set(decision.order)), 2)

    def test_empty_or_comment_only_config_file_uses_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "config" / "decomposer.yaml"
            config.parent.mkdir(parents=True)
            config.write_text("# comment only\n", encoding="utf-8")
            settings = load_settings(environ={"ASTRONOUS_HOME": str(root)})
            self.assertEqual(settings.max_minutes, 40)
            explicit = load_settings(config, environ={"ASTRONOUS_HOME": str(root)})
            self.assertEqual(explicit.max_minutes, 40)

    def test_read_queue_rejects_scalar_string_areas_instead_of_splitting_characters(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "queue.yaml"
            path.write_text("tasks:\n  - id: t1\n    areas: src/auth\n", encoding="utf-8")
            with self.assertRaises(ConfigError):
                read_queue(path)

    def test_negative_expected_files_is_refused_and_hyphenated_prose_is_preserved(self) -> None:
        decision = base.run([base.make_slice("a", expected_files=-5)])
        self.assertEqual(decision.outcome, "refused")
        self.assertTrue(any("expected_files" in error for error in decision.errors), decision.errors)

        slices = [
            base.make_slice("step-1"),
            base.make_slice(
                "step-2",
                after=["step-1"],
                text="Do the work.\nAfter step-1-cleanup, update the config.",
            ),
        ]
        task = base.run(slices).tasks[1]
        self.assertIn("After step-1-cleanup, update the config.", task.text)


if __name__ == "__main__":
    unittest.main()
