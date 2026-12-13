"""What reviewers, checks and batches conclude, read by the request state and by the merge train."""

import json
import unittest
from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from astronous.common.errors import StateError
from astronous.engine.state.model import Request
from astronous.engine.state.tracker import NewRequest
from astronous.engine.state.transitions import Order
from astronous.quality import precheck
from astronous.quality.collision import Report, parse_branches, scan
from astronous.quality.collision import build_settings as build_collision
from astronous.quality.merge_train import Candidate
from astronous.quality.merge_train.model import Batch
from astronous.quality.merge_train.train import ExitCode
from astronous.quality.roles import Expectations, load_config, validate_output
from astronous.quality.visual_check.catalog import parse_catalog
from astronous.quality.visual_check.evaluate import BatchResult, evaluate
from astronous.quality.visual_check.facts import read_facts
from astronous.quality.visual_check.plan import plan as plan_captures
from astronous.quality.visual_check.report import to_dict
from astronous.safety import guard
from tests.integration.world import CART, FactoryCase, git

FINDING = {
    "severity": "high",
    "reach": "default",
    "file": "shop/cart.py",
    "line": 5,
    "problem": "an empty cart raises",
    "fix": "return zero",
    "anchor_kind": "reproduction",
    "anchor": "subtotal([])",
}


class QualityCase(FactoryCase):
    def setUp(self) -> None:
        super().setUp()
        self.open_project()
        self.tracker = self.open_tracker()

    def request_in(self, stage: str, request_id: str = "cart-total") -> Request:
        self.deliver_branch(request_id, {"shop/total.py": "TOTAL = 1\n"})
        return self.bring_to(self.tracker, request_id, stage)

    def move_with(self, request: Request, to: str, content: Mapping[str, Any], reason: str = "") -> Request:
        return self.tracker.move(request.id, Order(to, reason, (self.evidence(content),)))


class RolesToStateTest(QualityCase):
    def review(self, request: Request, verdict: str, findings: list[dict[str, Any]]) -> dict[str, Any]:
        answer = {
            "verdict": verdict,
            "summary": "Read the whole diff.",
            "findings": findings,
            "reviewed_sha": request.branch.commit,
        }
        result = validate_output(
            load_config(), "code", json.dumps(answer), Expectations(tip_sha=request.branch.commit)
        )
        self.assertEqual(result.errors, ())
        assert result.normalized is not None
        return result.normalized

    def test_validated_approval_moves_the_request_to_the_batch(self) -> None:
        """What roles accepted is evidence as it is: it names the commit and says `APPROVE`."""
        request = self.request_in("review")
        self.assertEqual(self.move_with(request, "batch", self.review(request, "APPROVE", [])).stage, "batch")

    def test_changes_with_a_blocking_finding_never_reach_the_batch(self) -> None:
        """roles allows `CHANGES` only for a blocking defect, so no reason makes engine.state accept it."""
        request = self.request_in("review")
        verdict = self.review(request, "CHANGES", [FINDING])
        verdict |= {"commit": request.branch.commit, "round": request.round}
        with self.assertRaisesRegex(StateError, "CHANGES"):
            self.move_with(request, "batch", verdict, "minor")


class ChecksToStateTest(QualityCase):
    def test_approved_precheck_is_evidence_for_the_gate(self) -> None:
        """precheck writes `commit` and `passed`, the words engine.state reads."""
        request = self.request_in("gate")
        worktree = self.home / "workspaces" / request.id
        verdict = precheck.run(precheck.Request(str(worktree)), precheck.load_config(), self.clock)
        self.assertEqual((verdict.outcome.value, verdict.head), ("approved", request.branch.commit))
        self.assertEqual(self.move_with(request, "review", verdict.to_dict()).stage, "review")


class VisualCheckTest(QualityCase):
    def setUp(self) -> None:
        super().setUp()
        self.catalog = parse_catalog({"scenes": [{"id": "dashboard"}, {"id": "cart-page"}]})

    def capture(self) -> BatchResult:
        """Write the planned frames as a capture job would, then judge them."""
        folder = self.home / "captures"
        for shot in plan_captures(self.catalog, "1", None).captures:
            frame = folder / shot.id / "frames" / f"frame-{shot.frame}.ppm"
            frame.parent.mkdir(parents=True)
            frame.write_bytes(b"P6\n32 18\n255\n" + bytes(range(40, 168)) * 13 + bytes(64))
            (folder / shot.id / "log.txt").write_text("validation summary: errors=0\n", encoding="utf-8")
        return evaluate(self.catalog, "1", read_facts(self.catalog, folder))

    def test_judged_frames_satisfy_the_scenes_asked_of_the_image_reviewer(self) -> None:
        result = self.capture()
        self.assertEqual(result.verdict, "PASS")
        images = [
            {"file": scene.image, "seen": "a page", "task_defect": "none", "other_defect": "none"}
            | {"delivery_proof": "yes"}
            for scene in result.scenes
        ]
        answer = {"verdict": "APPROVE", "summary": "Both pages are drawn.", "images": images}
        expected = Expectations(image_count=len(images), required_scenes=result.required)
        validation = validate_output(load_config(), "image", json.dumps(answer), expected)
        self.assertEqual(validation.errors, ())

    def test_passing_visual_check_is_evidence_for_the_approval(self) -> None:
        """The caller names the commits: frames cannot say which work they show."""
        request = self.request_in("evidence")
        evidence = to_dict(self.capture(), {request.id: request.branch.commit})
        self.assertEqual(self.move_with(request, "approval", evidence).stage, "approval")


class MergeTrainToStateTest(QualityCase):
    def assemble(self, request: Request) -> Batch:
        self.train = self.open_train([Candidate(request.id, request.branch.commit, "low")])
        outcome = self.train.assemble()
        assert outcome.batch is not None
        return outcome.batch

    def test_tested_batch_is_evidence_for_its_requests(self) -> None:
        """`Batch.verdict` is the evidence; `to_dict` is the stored form."""
        request = self.request_in("tests")
        batch = self.assemble(request)
        self.assertTrue(batch.tested_commit)
        self.assertEqual(self.move_with(request, "evidence", batch.verdict()).stage, "evidence")

    def test_landed_batch_closes_its_request_with_proof_from_git(self) -> None:
        request = self.request_in("approval")
        batch = self.assemble(request)
        self.assertEqual(self.tracker.reconcile(), ([], []))
        self.assertEqual(self.train.approve(batch.number, by="owner").code, ExitCode.DONE)
        changes, problems = self.tracker.reconcile()
        self.assertEqual(([change.to for change in changes], problems), (["main"], []))


class StateToMergeTrainTest(QualityCase):
    def test_stored_commit_and_dependencies_are_what_the_train_needs(self) -> None:
        first = self.request_in("batch")
        self.deliver_branch("cart-label", {"shop/label.py": "LABEL = 1\n"})
        second = self.tracker.create(NewRequest("cart-label", depends_on=(first.id,)))
        candidates = [
            Candidate(item.id, item.branch.commit, "low", depends_on=item.depends_on, ready_since=item.since)
            for item in (second, first)
        ]
        (batch,) = self.open_train(candidates).plan().batches
        self.assertEqual([item.id for item in batch.candidates], ["cart-total", "cart-label"])

    def test_stored_request_carries_the_risk_that_chooses_its_track(self) -> None:
        """merge_train isolates a candidate without `risk`, and metrics forecasts by it."""
        self.request_in("batch")
        record = json.loads((self.requests_dir / "open" / "cart-total.json").read_text(encoding="utf-8"))
        self.assertLessEqual({"risk", "areas"}, set(record))


class CollisionToMergeTrainTest(QualityCase):
    def both(self, name: str, mine: str, theirs: str) -> tuple[Report, Batch]:
        """Let two branches write one file; return what the scan says and the batch made of them."""
        commits = {
            "cart-total": self.deliver_branch("cart-total", {name: mine}),
            "cart-label": self.deliver_branch("cart-label", {name: theirs}),
        }
        for request_id in commits:
            self.tracker.create(NewRequest(request_id))
        requests = {item: self.tracker.move(item, Order("build")) for item in commits}
        branches = parse_branches(
            {item: {"path": str(self.code), "ref": found.branch.name} for item, found in requests.items()}
        )
        report = scan(branches, replace(build_collision({}), compare_with_base=False))
        self.assertEqual(report.unchecked, ())
        candidates = [Candidate(item, commit, "low") for item, commit in commits.items()]
        batch = self.open_train(candidates).assemble().batch
        assert batch is not None
        return report, batch

    def test_conflict_seen_while_working_is_the_one_that_leaves_the_batch(self) -> None:
        report, batch = self.both(
            "shop/cart.py",
            CART.replace("sum(prices)", "sum(prices) + 5"),
            CART.replace("sum(prices)", "max(prices)"),
        )
        self.assertTrue(report.at_least("high"))
        self.assertEqual(
            [(item.kind, item.files) for item in batch.ejections], [("conflict", ("shop/cart.py",))]
        )

    def test_branches_without_a_collision_travel_together(self) -> None:
        report, batch = self.both(
            "shop/cart.py", CART.replace("sum(", "max("), CART.replace("credits", "points")
        )
        self.assertFalse(report.at_least("high"))
        self.assertEqual((len(batch.branches), batch.ejections), (2, ()))

    def test_two_changelog_entries_are_kept_by_both_modules(self) -> None:
        report, batch = self.both("CHANGELOG.md", "# Changes\n\n- total\n", "# Changes\n\n- label\n")
        self.assertEqual((report.collisions, len(batch.branches), batch.ejections), ((), 2, ()))

    def test_append_only_file_without_a_warning_does_not_stop_a_branch(self) -> None:
        """collision `append_only` and merge_train `union_files` name the same files."""
        start = "# runtime packages\n"
        report, batch = self.both("requirements.txt", f"{start}alpha==1\n", f"{start}beta==2\n")
        self.assertEqual((report.collisions, batch.ejections), ((), ()))

    def test_two_versions_of_one_package_are_not_joined_silently(self) -> None:
        start = "# runtime packages\n"
        report, batch = self.both("requirements.txt", f"{start}alpha==1\n", f"{start}alpha==2\n")
        self.assertTrue(report.collisions)
        self.assertEqual((len(batch.branches), len(batch.ejections)), (1, 1))


class PrecheckToMergeTrainTest(QualityCase):
    REGISTRY = {"files": ["*.registry"], "pattern": "register\\([a-z_]+"}

    def check(self, request_id: str) -> tuple[dict[str, Any], precheck.Config]:
        config_file = self.home / "config" / "precheck.yaml"
        config_file.parent.mkdir(parents=True, exist_ok=True)
        rule = {"name": "events", "files": ["*.registry"], "declaration": "register\\(([a-z_]+)"}
        config_file.write_text(json.dumps({"registries": [rule]}), encoding="utf-8")
        config, worktree = precheck.load_config(config_file), self.home / "workspaces" / request_id
        return precheck.run(precheck.Request(str(worktree)), config, self.clock).to_dict(), config

    def test_name_declared_by_two_approved_branches_is_refused_when_they_meet(self) -> None:
        commits = {
            name: self.deliver_branch(name, {f"{name}.registry": "register(paid)\n"})
            for name in ("cart-total", "cart-label")
        }
        self.assertEqual([self.check(name)[0]["verdict"] for name in commits], ["approved", "approved"])
        candidates = [Candidate(name, commit, "low") for name, commit in commits.items()]
        batch = self.open_train(candidates, unique_declarations=[self.REGISTRY]).assemble().batch
        assert batch is not None
        self.assertEqual((len(batch.branches), len(batch.ejections)), (1, 1))

    def test_verdict_is_stale_after_the_base_enters_the_branch(self) -> None:
        self.deliver_branch("cart-label", {"shop/label.py": "LABEL = 1\n"})
        landed = self.deliver_branch("cart-total", {"shop/total.py": "TOTAL = 1\n"})
        stored, config = self.check("cart-label")
        worktree = self.home / "workspaces" / "cart-label"
        self.assertTrue(precheck.is_current(stored, worktree, config))
        train = self.open_train([Candidate("cart-total", landed, "low")])
        train.assemble()
        self.assertEqual(train.approve(1, by="owner").code, ExitCode.DONE)
        git(self.code, "fetch", "-q")
        git(worktree, "merge", "-q", "--no-edit", "origin/main")
        self.assertFalse(precheck.is_current(stored, worktree, config))


class RolesToGuardTest(unittest.TestCase):
    def test_guard_lets_only_the_roles_with_write_access_write(self) -> None:
        policy = guard.load_policy()
        for name, role in load_config().roles.items():
            event = guard.Event("write", path="/work/shop/cart.py", role=name)
            self.assertEqual(guard.evaluate(event, policy).allowed, not role.read_only, name)


if __name__ == "__main__":
    unittest.main()
