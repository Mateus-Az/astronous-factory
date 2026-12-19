import contextlib
import io
import json
import random
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import yaml

from astronous.common.errors import ConfigError, StateError
from astronous.planning.decomposer import (
    QueueTask,
    Request,
    build_settings,
    decompose,
    load_settings,
    main,
    parse_request,
)
from astronous.planning.decomposer.areas import stays_inside_repository
from astronous.planning.decomposer.graph import find_cycle, stable_order
from astronous.planning.decomposer.model import MalformedRequestError
from astronous.planning.decomposer.resume import ContinuationError, draft_continuation
from astronous.planning.decomposer.store import read_queue, save_decision

NOW = 1_700_000_000.0
SETTINGS = build_settings({"plans_dir": "/unused/plans", "registry_file": "/unused/parents.json"})
CRITERIA = ["test suite passes 3 of 3", "log shows zero errors"]


def make_slice(key: str, **changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "key": key,
        "title": f"Title {key}",
        "text": "Do the work.",
        "areas": ["tools/qa"],
        "estimate_minutes": 25,
        "risk": "low",
        "surfaces": ["tooling"],
        "criteria": list(CRITERIA),
    }
    return {**base, **changes}


def make_request(slices: list[dict[str, Any]], **changes: Any) -> Request:
    return Request(summary="a request", slices=slices, **changes)


def run(slices: list[dict[str, Any]], queue: list[QueueTask] | None = None, **changes: Any):
    return decompose(make_request(slices, **changes), queue or [], SETTINGS, NOW)


class RefusalTest(unittest.TestCase):
    def assert_refused(self, decision, fragment: str) -> None:
        self.assertEqual(decision.outcome, "refused")
        self.assertTrue(any(fragment in error for error in decision.errors), decision.errors)
        self.assertEqual(decision.tasks, ())

    def test_missing_criteria_refuses(self) -> None:
        self.assert_refused(run([make_slice("a", criteria=[])]), "no done criterion")

    def test_vague_criterion_without_proof_refuses(self) -> None:
        self.assert_refused(run([make_slice("a", criteria=["make it prettier"])]), "vague")

    def test_vague_criterion_with_a_number_is_accepted(self) -> None:
        decision = run([make_slice("a", criteria=["improve the frame cost to 2 ms or less"])])
        self.assertEqual(decision.outcome, "accepted")

    def test_estimate_above_the_ceiling_refuses(self) -> None:
        self.assert_refused(run([make_slice("a", estimate_minutes=75)]), "estimate_minutes")

    def test_estimate_must_be_a_whole_number_of_minutes(self) -> None:
        for bad in (0, "20", True, None):
            with self.subTest(estimate=bad):
                self.assert_refused(run([make_slice("a", estimate_minutes=bad)]), "estimate_minutes")

    def test_ceiling_comes_from_the_settings(self) -> None:
        settings = build_settings({"max_minutes": 10})
        decision = decompose(make_request([make_slice("a", estimate_minutes=25)]), [], settings, NOW)
        self.assertEqual(decision.outcome, "refused")

    def test_too_many_expected_files_refuses(self) -> None:
        self.assert_refused(run([make_slice("a", expected_files=11)]), "expected_files")

    def test_broad_area_refuses(self) -> None:
        self.assert_refused(run([make_slice("a", areas=["src/"])]), "too broad")

    def test_area_must_be_a_list_of_paths(self) -> None:
        self.assert_refused(run([make_slice("a", areas=[])]), "areas")
        self.assert_refused(run([make_slice("a", areas=["a b; rm"])]), "areas")

    def test_text_that_points_at_another_slice_refuses(self) -> None:
        decision = run([make_slice("a", text="Apply the same method as the other one.")])
        self.assert_refused(decision, "depends on another slice")

    def test_self_contained_text_is_accepted(self) -> None:
        text = "Rename the parser in tools/qa/parse.py using a codemod."
        self.assertEqual(run([make_slice("a", text=text)]).outcome, "accepted")

    def test_id_already_in_the_queue_refuses(self) -> None:
        queue = [QueueTask(id="existing")]
        self.assert_refused(run([make_slice("a", id="existing")], queue), "already exists")

    def test_duplicate_keys_refuse(self) -> None:
        self.assert_refused(run([make_slice("a"), make_slice("a", id="other")]), "slice key a is used twice")

    def test_duplicate_ids_refuse(self) -> None:
        slices = [make_slice("a", id="same"), make_slice("b", id="same")]
        self.assert_refused(run(slices), "task id same is used twice")

    def test_id_must_be_lowercase_words(self) -> None:
        self.assert_refused(run([make_slice("a", id="Bad_ID")]), "is invalid")

    def test_empty_request_text_refuses(self) -> None:
        decision = decompose(Request(summary="  ", slices=[make_slice("a")]), [], SETTINGS, NOW)
        self.assert_refused(decision, "request text is empty")

    def test_unknown_risk_and_surface_refuse(self) -> None:
        self.assert_refused(run([make_slice("a", risk="extreme")]), "risk")
        self.assert_refused(run([make_slice("a", surfaces=["moon"])]), "surfaces")

    def test_empty_request_refuses(self) -> None:
        self.assert_refused(run([]), "no slices")

    def test_every_error_is_listed_and_nothing_is_built(self) -> None:
        decision = run([make_slice("a", estimate_minutes=75, criteria=[])])
        self.assertEqual(len(decision.errors), 2)
        self.assertEqual(decision.order, ())

    def test_exact_size_ceilings_pass_while_booleans_and_blank_criteria_refuse(self) -> None:
        boundary = make_slice("a", estimate_minutes=SETTINGS.max_minutes, expected_files=SETTINGS.max_files)
        self.assertEqual(run([boundary]).outcome, "accepted")
        for changes, fragment in (
            ({"expected_files": True}, "expected_files"),
            ({"criteria": ["   "]}, "no done criterion"),
            ({"after": [True]}, "after"),
            ({"items": [False]}, "items"),
        ):
            with self.subTest(changes=changes):
                self.assert_refused(run([make_slice("a", **changes)]), fragment)

    def test_missing_keys_and_symbol_only_titles_use_safe_fallbacks(self) -> None:
        keyless = make_slice("a", title="!!!")
        keyless.pop("key")
        self.assertEqual(run([keyless]).order, ("slice",))
        broken = {**keyless, "criteria": []}
        self.assertTrue(any(error.startswith("s1:") for error in run([broken]).errors))


class DependencyTest(unittest.TestCase):
    def test_slices_come_out_blockers_first_with_final_ids(self) -> None:
        slices = [
            make_slice("c", after=["b"], text="Do it.\nDepends on b, which is not queued yet\nThen finish."),
            make_slice("a"),
            make_slice("b", after=["a"]),
        ]
        decision = run(slices)
        self.assertEqual(decision.order, ("title-a", "title-b", "title-c"))
        last = decision.tasks[2]
        self.assertEqual(last.after, ("title-b",))
        self.assertEqual(last.text.count("Depends on"), 1)
        self.assertNotIn("not queued yet", last.text)
        self.assertTrue(last.text.endswith("Depends on: title-b"))

    def test_same_facts_in_any_order_give_the_same_plan(self) -> None:
        slices = [
            make_slice("a"),
            make_slice("b", after=["a"]),
            make_slice("c", after=["a"]),
            make_slice("d", after=["b", "c"]),
        ]
        expected = run(slices).order
        for seed in range(10):
            shuffled = random.Random(seed).sample(slices, len(slices))
            order = run(shuffled).order
            self.assertLess(order.index("title-a"), order.index("title-b"))
            self.assertLess(order.index("title-c"), order.index("title-d"))
        self.assertEqual(run(slices).order, expected)

    def test_a_slice_cannot_depend_on_itself(self) -> None:
        self.assertIn("a: depends on itself", run([make_slice("a", after=["a"])]).errors)

    def test_unknown_blocker_refuses(self) -> None:
        decision = run([make_slice("a", after=["ghost"])])
        self.assertTrue(any("ghost" in error for error in decision.errors))

    def test_a_queued_task_is_a_valid_blocker(self) -> None:
        decision = run([make_slice("a", after=["queued-one"])], [QueueTask(id="queued-one")])
        self.assertEqual(decision.tasks[0].after, ("queued-one",))

    def test_cycle_is_named_in_full(self) -> None:
        slices = [make_slice("a", after=["c"]), make_slice("b", after=["a"]), make_slice("c", after=["b"])]
        self.assertIn("dependency cycle: a -> c -> b -> a", run(slices).errors)

    def test_cycle_report_omits_leading_nodes_outside_the_cycle(self) -> None:
        slices = [
            make_slice("stem", after=["a"]),
            make_slice("a", after=["b"]),
            make_slice("b", after=["a"]),
        ]
        self.assertIn("dependency cycle: a -> b -> a", run(slices).errors)

    def test_sentence_starting_with_a_longer_word_than_the_blocker_stays_in_text(self) -> None:
        slices = [
            make_slice("a"),
            make_slice("b", after=["a"], text="Do it.\nAfter alpha finishes, keep going."),
        ]
        decision = run(slices)
        self.assertIn("After alpha finishes, keep going.", decision.tasks[1].text)

    def test_graph_helpers_agree_on_acyclic_input(self) -> None:
        graph = {"x": ["y"], "y": [], "z": []}
        self.assertIsNone(find_cycle(graph))
        self.assertEqual(stable_order(graph), ["y", "x", "z"])


class StrategyTest(unittest.TestCase):
    def three_steps(self, **changes: Any):
        slices = [
            make_slice("e", phase="expand", areas=["tools/e"]),
            make_slice("m1", phase="migrate", after=["e"], areas=["tools/m1"]),
            make_slice("m2", phase="migrate", after=["e"], areas=["tools/m2"]),
            make_slice("c", phase="contract", after=["m1", "m2"], areas=["tools/c"]),
        ]
        for index, value in changes.items():
            slices[int(index[1])][index[3:]] = value
        return run(slices, strategy="expand_contract")

    def test_expand_migrate_contract_is_accepted(self) -> None:
        decision = self.three_steps()
        self.assertEqual(decision.outcome, "split")
        self.assertEqual((decision.order[0], decision.order[-1]), ("title-e", "title-c"))
        self.assertEqual(
            [task.phase for task in decision.tasks], ["expand", "migrate", "migrate", "contract"]
        )

    def test_missing_migration_or_wrong_contract_count_refuses(self) -> None:
        no_migrate = [
            make_slice("e", phase="expand", areas=["tools/e"]),
            make_slice("c", phase="contract", after=["e"], areas=["tools/c"]),
        ]
        self.assertTrue(
            any("at least one migrate" in e for e in run(no_migrate, strategy="expand_contract").errors)
        )
        two_contracts = self.three_steps(i2_phase="contract", i2_after=["m1"], i3_after=["m1"])
        self.assertTrue(any("one contract slice" in e for e in two_contracts.errors))

    def test_contraction_that_forgets_a_migration_refuses(self) -> None:
        decision = self.three_steps(i3_after=["m1"])
        self.assertTrue(any("m2 is missing" in error for error in decision.errors))

    def test_migration_that_ignores_the_expansion_refuses(self) -> None:
        decision = self.three_steps(i1_after=[])
        self.assertTrue(any("must depend on the expansion" in error for error in decision.errors))

    def test_two_expansions_refuse(self) -> None:
        decision = self.three_steps(i1_phase="expand")
        self.assertTrue(any("one expand slice" in error for error in decision.errors))

    def test_missing_expansion_refuses(self) -> None:
        decision = self.three_steps(i0_phase="migrate")
        self.assertTrue(any("one expand slice" in error for error in decision.errors))

    def test_unknown_phase_is_named(self) -> None:
        decision = self.three_steps(i1_phase="rewrite")
        self.assertTrue(any("m1: in expand_contract the phase must be" in error for error in decision.errors))

    def test_phase_outside_the_strategy_refuses(self) -> None:
        self.assertIn("phase only applies", run([make_slice("a", phase="migrate")]).errors[0])

    def test_unknown_strategy_refuses(self) -> None:
        self.assertIn("unknown strategy", run([make_slice("a")], strategy="big-bang").errors[0])


class ParentAndQueueTest(unittest.TestCase):
    def test_parent_already_running_refuses_with_its_state(self) -> None:
        queue = [QueueTask(id="parent", state="build")]
        decision = run([make_slice("a")], queue, parent="parent")
        self.assertTrue(any("state build" in error for error in decision.errors))

    def test_parent_that_is_not_queued_refuses(self) -> None:
        self.assertTrue(any("not in the queue" in e for e in run([make_slice("a")], parent="nope").errors))

    def test_children_of_a_waiting_parent_carry_the_parent(self) -> None:
        queue = [QueueTask(id="parent", state="queued")]
        decision = run([make_slice("a"), make_slice("b", after=["a"])], queue, parent="parent")
        self.assertEqual(decision.outcome, "split")
        self.assertTrue(all(task.parent == "parent" for task in decision.tasks))

    def test_slice_waits_for_a_running_task_that_shares_a_path(self) -> None:
        queue = [QueueTask(id="busy", areas=(str(Path("tools/qa/render")),), state="build")]
        task = run([make_slice("a", areas=["tools/qa"])], queue).tasks[0]
        self.assertEqual(task.waits_for, ("busy",))

    def test_slice_does_not_wait_for_a_neighbor_with_a_similar_name(self) -> None:
        queue = [QueueTask(id="busy", areas=("tools/qa-extra",), state="build")]
        self.assertEqual(run([make_slice("a", areas=["tools/qa"])], queue).tasks[0].waits_for, ())

    def test_slice_does_not_wait_for_a_longer_name_that_starts_the_same(self) -> None:
        queue = [QueueTask(id="busy", areas=("tools/qa",), state="build")]
        self.assertEqual(run([make_slice("a", areas=["tools/qa-extra"])], queue).tasks[0].waits_for, ())

    def test_slice_waits_for_a_running_task_inside_its_area(self) -> None:
        queue = [QueueTask(id="busy", areas=("tools/qa",), state="build")]
        self.assertEqual(run([make_slice("a", areas=["tools/qa/deep"])], queue).tasks[0].waits_for, ("busy",))

    def test_slice_waits_for_a_running_task_that_owns_the_repository_root(self) -> None:
        queue = [QueueTask(id="repo-wide", areas=(".",), state="build")]
        self.assertEqual(run([make_slice("a")], queue).tasks[0].waits_for, ("repo-wide",))

    def test_slice_does_not_wait_for_a_task_that_is_not_running(self) -> None:
        queue = [QueueTask(id="idle", areas=("tools/qa",), state="queued")]
        self.assertEqual(run([make_slice("a")], queue).tasks[0].waits_for, ())

    def test_shared_tracker_items_warn_about_a_duplicate(self) -> None:
        queue = [QueueTask(id="old", items=("ITEM-7",))]
        decision = run([make_slice("a", items=["ITEM-7"])], queue)
        self.assertEqual(decision.outcome, "accepted")
        self.assertIn("possible duplicate", decision.warnings[0])


class AcceptedPlanTest(unittest.TestCase):
    def test_single_slice_is_accepted_with_criteria_in_the_text(self) -> None:
        decision = run([make_slice("a")])
        self.assertEqual(decision.outcome, "accepted")
        self.assertIn("Acceptance criteria:\n- test suite passes 3 of 3", decision.tasks[0].text)

    def test_existing_criteria_heading_is_not_repeated(self) -> None:
        text = "Do it.\n\nAcceptance criteria:\n- done"
        self.assertEqual(run([make_slice("a", text=text)]).tasks[0].text.count("Acceptance criteria:"), 1)

    def test_id_is_a_slug_of_the_title_unless_given(self) -> None:
        self.assertEqual(run([make_slice("a", title="Fix the Café parser!")]).order, ("fix-the-cafe-parser",))
        self.assertEqual(run([make_slice("a", id="custom-id")]).order, ("custom-id",))

    def test_slug_never_ends_with_a_hyphen_after_cutting(self) -> None:
        title = "a" * 39 + " tail"
        self.assertEqual(run([make_slice("a", title=title)]).order, ("a" * 39,))

    def test_decision_id_comes_from_the_clock_and_the_first_task(self) -> None:
        self.assertEqual(run([make_slice("a")]).id, "20231114-221320-title-a")

    def test_to_dict_leaves_out_empty_optional_fields(self) -> None:
        task = run([make_slice("a")]).to_dict()["tasks"][0]
        self.assertNotIn("after", task)
        self.assertNotIn("waits_for", task)
        self.assertEqual(task["estimate_minutes"], 25)

    def test_an_absolute_path_of_this_system_is_never_an_area(self) -> None:
        self.assertTrue(stays_inside_repository(str(Path("tools/qa"))))
        self.assertFalse(stays_inside_repository(str(Path.cwd())))

    def test_emitted_task_normalizes_areas_and_keeps_continues_from(self) -> None:
        task = run([make_slice("a", areas=["./tools/qa/"], continues_from="prev-1")]).tasks[0]
        self.assertEqual(task.areas, ("tools/qa",))
        self.assertEqual(task.continues_from, "prev-1")


class RequestParsingTest(unittest.TestCase):
    def test_top_level_title_makes_a_one_slice_request(self) -> None:
        request = parse_request("request: x\ntitle: T\ntext: t\n")
        self.assertEqual(len(request.slices), 1)

    def test_invalid_text_is_malformed(self) -> None:
        for text in ("a: [", "- just\n- a list\n", "slices: [1, 2]"):
            with self.subTest(text=text), self.assertRaises(MalformedRequestError):
                parse_request(text)


class SettingsTest(unittest.TestCase):
    def test_defaults_load(self) -> None:
        self.assertEqual(build_settings().max_minutes, 40)

    def test_user_values_override_defaults(self) -> None:
        self.assertEqual(build_settings({"max_files": 3}).max_files, 3)

    def test_wrong_types_and_bad_patterns_are_config_errors(self) -> None:
        for overrides in (
            {"max_files": "ten"},
            {"max_minutes": True},
            {"max_minutes": 0},
            {"broad_areas": "src"},
            {"vague_terms": ["("]},
        ):
            with self.subTest(overrides=overrides), self.assertRaises(ConfigError):
                build_settings(overrides)

    def test_non_mapping_config_and_malformed_queue_are_config_errors(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            bad_config = Path(directory) / "config.yaml"
            bad_config.write_text("- not-a-mapping\n", encoding="utf-8")
            with self.assertRaisesRegex(ConfigError, "mapping"):
                load_settings(bad_config)
            bad_queue = Path(directory) / "queue.yaml"
            for content, pattern in (
                ("tasks: nope\n", "tasks"),
                ("tasks:\n  - areas: [tools/a]\n", "id"),
            ):
                bad_queue.write_text(content, encoding="utf-8")
                with self.subTest(content=content), self.assertRaisesRegex(ConfigError, pattern):
                    read_queue(bad_queue)

    def test_missing_explicit_config_file_is_an_error(self) -> None:
        with self.assertRaisesRegex(ConfigError, "does not exist"):
            load_settings(Path("/nonexistent/decomposer.yaml"))

    def test_missing_queue_snapshot_is_an_error(self) -> None:
        with self.assertRaisesRegex(ConfigError, "does not exist"):
            read_queue(Path("/nonexistent/queue.yaml"))

    def test_missing_default_config_file_means_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            settings = load_settings(environ={"ASTRONOUS_HOME": directory})
        self.assertEqual(settings.plans_dir, Path(directory) / "decomposer" / "plans")


class ContinuationTest(unittest.TestCase):
    REPORT = (
        "# Report\n\n## Done\n- x\n\n## Remaining\n"
        "- Port the exporter. It still uses the old format.\n"
        "- Windows not verified, no evidence yet\n"
        "- Add the retry path\n\n## Notes\n- y\n"
    )

    def draft(self, report: str, queue_ids: set[str] | None = None) -> dict[str, Any]:
        task = QueueTask(id="front", areas=("tools/x",), risk="high", surfaces=("api",))
        return draft_continuation(task, report, queue_ids or {"front"}, SETTINGS)

    def test_each_work_item_becomes_a_slice_that_follows_the_task(self) -> None:
        slices = self.draft(self.REPORT)["slices"]
        self.assertEqual([entry["id"] for entry in slices], ["front-c1", "front-c2"])
        self.assertTrue(all(entry["after"] == ["front"] for entry in slices))
        self.assertEqual(slices[0]["title"], "Port the exporter")
        self.assertEqual(slices[0]["areas"], ["tools/x"])

    def test_gaps_in_proof_are_not_work(self) -> None:
        self.assertEqual(len(self.draft(self.REPORT)["slices"]), 2)

    def test_ids_skip_the_ones_already_queued(self) -> None:
        slices = self.draft(self.REPORT, {"front", "front-c1"})["slices"]
        self.assertEqual(slices[0]["id"], "front-c2")

    def test_missing_section_or_nothing_left_is_an_error(self) -> None:
        for report in ("# Report\n", "## Remaining\n- Nothing\n", "## Remaining\n- no evidence on Windows\n"):
            with self.subTest(report=report), self.assertRaises(ContinuationError):
                self.draft(report)

    def test_the_draft_is_refused_until_criteria_and_estimate_are_added(self) -> None:
        request = parse_request(json.dumps(self.draft(self.REPORT)))
        decision = decompose(request, [QueueTask(id="front")], SETTINGS, NOW)
        self.assertEqual(decision.outcome, "refused")

    def test_single_paragraph_remaining_keeps_task_metadata_and_caps_title(self) -> None:
        report = "## Remaining\n" + "Port the long exporter " * 6
        (entry,) = self.draft(report)["slices"]
        self.assertEqual(
            (entry["continues_from"], entry["risk"], entry["surfaces"]), ("front", "high", ["api"])
        )
        self.assertEqual(len(entry["title"]), 80)


class CommandLineTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.plans = self.directory / "plans"
        self.registry = self.directory / "parents.json"
        queue = {"tasks": [{"id": "parent", "areas": ["tools/p"], "stage": "queue"}]}
        (self.directory / "queue.yaml").write_text(yaml.safe_dump(queue))
        config = {"queue_file": str(self.directory / "queue.yaml"), "plans_dir": str(self.plans)}
        config["registry_file"] = str(self.registry)
        (self.directory / "config.yaml").write_text(yaml.safe_dump(config))

    def run_command(self, *words: str, stdin: str = "") -> tuple[int, str]:
        out = io.StringIO()
        arguments = ["--config", str(self.directory / "config.yaml"), *words]
        code = main(arguments, clock=lambda: NOW, stdin=io.StringIO(stdin), stdout=out)
        return code, out.getvalue()

    def request_text(self, **changes: Any) -> str:
        body = {"request": "split it", "slices": [make_slice("a"), make_slice("b", after=["a"])], **changes}
        return json.dumps(body)

    def test_evaluate_prints_the_plan_and_writes_nothing(self) -> None:
        code, output = self.run_command("evaluate", "-", stdin=self.request_text())
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output)["outcome"], "split")
        self.assertFalse(self.plans.exists())

    def test_save_writes_the_plan_and_marks_the_parent(self) -> None:
        code, _ = self.run_command("save", "-", stdin=self.request_text(parent="parent"))
        self.assertEqual(code, 0)
        plan = yaml.safe_load(next(self.plans.glob("*.yaml")).read_text())
        self.assertEqual(plan["order"], ["title-a", "title-b"])
        self.assertEqual(
            json.loads(self.registry.read_text())["parent"]["replaced_by"], ["title-a", "title-b"]
        )
        self.assertEqual(list(self.plans.glob(".*")), [])

    def test_refused_request_exits_one_and_saves_nothing(self) -> None:
        text = json.dumps({"request": "x", "slices": [make_slice("a", criteria=[])]})
        code, output = self.run_command("save", "-", stdin=text)
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(output)["outcome"], "refused")
        self.assertFalse(self.plans.exists())

    def test_saving_the_same_plan_twice_in_one_second_fails_loudly(self) -> None:
        self.run_command("save", "-", stdin=self.request_text())
        code, _ = self.run_command("save", "-", stdin=self.request_text())
        self.assertEqual(code, 2)

    def test_malformed_input_exits_two(self) -> None:
        code, _ = self.run_command("evaluate", "-", stdin="a: [")
        self.assertEqual(code, 2)

    def test_continue_prints_a_draft_and_exits_zero(self) -> None:
        report = self.directory / "report.md"
        report.write_text("## Remaining\n- Port the exporter\n")
        code, output = self.run_command("continue", "parent", "--report", str(report))
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output)["slices"][0]["id"], "parent-c1")

    def test_missing_request_file_names_path_and_what_to_do(self) -> None:
        missing = str(self.directory / "nope.yaml")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code, _ = self.run_command("evaluate", missing)
        self.assertEqual(code, 2)
        self.assertIn(missing, err.getvalue())
        self.assertIn("does not exist", err.getvalue())
        self.assertNotIn("[Errno 2]", err.getvalue())

    def test_continue_without_remaining_work_exits_one(self) -> None:
        report = self.directory / "report.md"
        report.write_text("## Remaining\n- None\n")
        self.assertEqual(self.run_command("continue", "parent", "--report", str(report))[0], 1)

    def test_continue_for_unknown_task_exits_one(self) -> None:
        report = self.directory / "report.md"
        report.write_text("## Remaining\n- Port the exporter\n")
        self.assertEqual(self.run_command("continue", "ghost", "--report", str(report))[0], 1)

    def test_saving_from_file_preserves_prior_parents_and_reports_registry_failure(self) -> None:
        queue = {
            "tasks": [
                {"id": "parent", "areas": ["tools/p"], "state": "queued"},
                {"id": "parent-2", "areas": ["tools/q"], "state": "queued"},
            ]
        }
        (self.directory / "queue.yaml").write_text(yaml.safe_dump(queue))
        first = self.directory / "req1.json"
        second = self.directory / "req2.json"
        first.write_text(self.request_text(parent="parent"))
        second.write_text(
            json.dumps({"request": "second", "parent": "parent-2", "slices": [make_slice("c")]})
        )
        self.assertEqual(self.run_command("save", str(first))[0], 0)
        self.assertEqual(self.run_command("save", str(second))[0], 0)
        registry = json.loads(self.registry.read_text())
        self.assertEqual(sorted(registry), ["parent", "parent-2"])
        decision = run([make_slice("d")], [QueueTask(id="parent-3", state="queued")], parent="parent-3")
        broken_settings = build_settings({"plans_dir": str(self.plans), "registry_file": str(self.registry)})
        with (
            mock.patch("astronous.planning.decomposer.store.write_json", side_effect=OSError("disk full")),
            self.assertRaisesRegex(StateError, "plan saved at"),
        ):
            save_decision(decision, broken_settings)


if __name__ == "__main__":
    unittest.main()
