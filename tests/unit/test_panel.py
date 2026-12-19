"""What the panel shows and does: attention first, whole stories, answers bound to a commit, restarts and scale."""

import contextlib
import io
import json
import os
import random
import signal
import socket
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path

from astronous.interface.panel import Panel, cli
from astronous.interface.panel.activity import MAX_EVENTS, Activity
from astronous.interface.panel.attention import describe_now
from astronous.interface.panel.index import RequestIndex, Search
from astronous.interface.panel.mirror import Mirror
from tests.unit.test_cli_home import example, make_home
from tests.unit.test_panel_world import (
    COMMIT,
    NEWER_COMMIT,
    NOW,
    SECRET,
    SHA256,
    Browser,
    PanelTest,
    make_event,
    make_question,
    make_request,
    make_settings,
)

FINAL = frozenset({"main", "cancelled"})


class IndexTest(unittest.TestCase):
    def test_open_and_longest_waiting_come_first_in_any_input_order(self) -> None:
        items = [make_request(1), make_request(9, "queue"), make_request(5, "main"), make_request(3, "main")]
        expected = ["r-00009", "r-00001", "r-00003", "r-00005"]
        for seed in range(5):
            random.Random(seed).shuffle(items)
            found = RequestIndex(items, FINAL).find(Search(), 0, 10)
            self.assertEqual([item["id"] for item in found["items"]], expected)

    def test_search_filters_and_pages(self) -> None:
        index = RequestIndex([make_request(n, "build" if n % 2 else "gate") for n in range(300)], FINAL)
        found = index.find(Search(stage="gate"), 100, 1000)
        self.assertEqual((found["total"], len(found["items"])), (150, 50))
        self.assertEqual(index.find(Search(text="REQUEST 299"), 0, 10)["total"], 1)
        self.assertEqual(index.find(Search(project="other"), 0, 10)["total"], 0)
        self.assertEqual(len(index.find(Search(), 0, 10_000)["items"]), 200)

    def test_replacing_does_not_disturb_readers_of_the_old_index(self) -> None:
        old = RequestIndex([make_request(1)], FINAL)
        new = old.replace([make_request(1, "gate"), make_request(2)])
        self.assertEqual((old.count_stages(), new.count_stages()), ({"build": 1}, {"gate": 1, "build": 1}))


class AttentionTest(unittest.TestCase):
    def describe(
        self, items: list[dict[str, object]], questions: list[dict[str, object]], activity: Activity
    ) -> dict[str, object]:
        status = {"now": NOW, "machines": [], "accounts": []}
        return describe_now(status, questions, RequestIndex(items, FINAL), activity, make_settings())

    def test_stuck_names_the_last_decision(self) -> None:
        activity = Activity()
        activity.add([make_event(1, "request/r-00001", reason="no account is free")])
        items = [
            make_request(1, since=NOW - 7200),
            make_request(2, since=NOW - 7199),
            make_request(3, "queue", since=0),
        ]
        shown = self.describe(items, [], activity)
        self.assertEqual(
            [(item["id"], item["why"]) for item in shown["stuck"]], [("r-00001", "no account is free")]
        )
        self.assertEqual(
            [(item["id"], item["why_kind"]) for item in shown["running"]], [("r-00002", "entered")]
        )

    def test_what_waits_for_a_person_is_not_called_stuck(self) -> None:
        items = [
            make_request(1, since=0),
            make_request(2, "approval", since=0),
            make_request(3, "escalated", since=0),
        ]
        shown = self.describe(items, [{"subject": "request/r-00001"}], Activity())
        self.assertEqual((shown["stuck_total"], shown["running_total"], shown["questions_total"]), (0, 0, 1))

    def test_machines_and_accounts_that_cannot_work_are_obstacles(self) -> None:
        status = {
            "now": NOW,
            "machines": [
                {"id": "machine-a", "state": "active", "reason": ""},
                {"id": "machine-b", "state": "lost"},
            ],
            "accounts": [{"id": "account-a", "state": "paused"}, {"id": "account-b", "state": "disabled"}],
        }
        shown = describe_now(status, [], RequestIndex([], FINAL), Activity(), make_settings())
        self.assertEqual([item["id"] for item in shown["obstacles"]], ["machine-b", "account-a"])

    def test_activity_counts_results_and_stays_bounded(self) -> None:
        activity = Activity()
        for number in range(3 * MAX_EVENTS):
            activity.add([make_event(number, f"request/{number}", "start_agent:builder")])
        activity.add([make_event(1, "request/a", "move:build", "gate.result is failed")])
        activity.add(
            [make_event(2, "request/a", "move:batch", "review.result is approve; review.missing is []")]
        )
        shown = activity.summarize()
        self.assertEqual(shown["decisions"], MAX_EVENTS)
        self.assertEqual(
            shown["checks"],
            [{"id": "gate", "passed": 0, "failed": 1}, {"id": "review", "passed": 1, "failed": 0}],
        )
        self.assertIsNone(activity.last_about("request/1"))


class MirrorTest(PanelTest):
    def setUp(self) -> None:
        super().setUp()
        self.mirror = Mirror(self.connect(), FINAL, lambda: self.now)

    def test_every_page_of_requests_is_read_once(self) -> None:
        self.factory.add(*(make_request(number) for number in range(250)))
        self.mirror.refresh()
        self.assertEqual(len(self.mirror.view.index), 250)
        self.assertEqual(self.factory.calls.count(("GET", "requests")), 3)

    def test_only_what_changed_is_read_again(self) -> None:
        self.factory.add(*(make_request(number) for number in range(250)))
        self.mirror.refresh()
        self.factory.calls.clear()
        self.factory.add(make_request(7, "gate"))
        self.factory.decide("request/r-00007", "move:gate")
        self.mirror.refresh()
        self.assertEqual(self.mirror.view.index.count_stages(), {"build": 249, "gate": 1})
        self.assertNotIn(("GET", "requests"), self.factory.calls)

    def test_a_change_without_a_decision_is_found_by_the_totals(self) -> None:
        self.factory.add(make_request(1))
        self.mirror.refresh()
        self.factory.add(make_request(1, "gate"))
        self.now += 11
        self.mirror.refresh()
        self.assertEqual(self.mirror.view.index.count_stages(), {"gate": 1})

    def test_many_changes_at_once_become_one_full_read(self) -> None:
        self.factory.add(*(make_request(number) for number in range(80)))
        self.mirror.refresh()
        for number in range(80):
            self.factory.add(make_request(number, title="new"))
            self.factory.decide(f"request/r-{number:05d}")
        self.mirror.refresh()
        self.factory.calls.clear()
        self.now += 11
        self.mirror.refresh()
        self.assertEqual(self.mirror.view.index.find(Search(text="new"), 0, 1)["total"], 80)
        self.assertEqual(self.factory.calls.count(("GET", "requests")), 1)

    def test_a_request_that_is_gone_does_not_stop_the_panel(self) -> None:
        self.mirror.refresh()
        self.factory.decide("request/r-gone")
        self.mirror.refresh()
        self.assertEqual(self.mirror.view.problem, "")

    def test_only_the_newest_decisions_of_a_long_journal_are_read(self) -> None:
        for number in range(3000):
            self.factory.decide(f"request/r-{number}")
        self.mirror.refresh()
        self.assertEqual(self.mirror.activity.summarize()["decisions"], 200)
        self.assertIsNotNone(self.mirror.activity.last_about("request/r-2999"))
        self.assertLess(self.factory.calls.count(("GET", "events")), 40)

    def test_a_heartbeat_is_not_a_change(self) -> None:
        self.mirror.refresh()
        seen = self.mirror.view.revision
        self.factory.status["now"] += 10
        self.factory.status["machines"][0].update(seen_at=NOW + 10, free={"cpu": 3})
        self.mirror.refresh()
        self.assertEqual(self.mirror.view.revision, seen)
        self.factory.status["machines"][0].update(state="lost")
        self.mirror.refresh()
        self.assertNotEqual(self.mirror.view.revision, seen)


class PanelBehaviorTest(PanelTest):
    def setUp(self) -> None:
        super().setUp()
        self.factory.add(make_request(1))
        question = make_question()
        self.factory.questions[question["id"]] = question
        self.question = question["id"]

    def test_an_answer_goes_out_with_the_commit_shown_and_the_configured_person(self) -> None:
        browser = self.open_browser(self.open_panel())
        shown = browser.read("/api/now")["questions"][0]
        self.assertEqual((shown["basis"], shown["evidence"][0]["sha256"]), (COMMIT, SHA256))
        body = {"question": self.question, "answer": "approve", "basis": COMMIT, "note": "", "by": "somebody"}
        self.assertEqual(browser.post("/api/answer", body)[0], 200)
        sent = {"question": self.question, "answer": "approve", "basis": COMMIT, "note": "", "by": "owner"}
        self.assertEqual(self.factory.answers, [sent])
        self.assertEqual(browser.read("/api/now")["questions"], [])

    def test_an_answer_about_changed_work_is_refused_and_explained(self) -> None:
        browser = self.open_browser(self.open_panel())
        self.factory.questions[self.question]["basis"] = NEWER_COMMIT
        status, body = browser.post(
            "/api/answer", {"question": self.question, "answer": "approve", "basis": COMMIT}
        )
        self.assertEqual((status, body["error"]["code"]), (409, "stale_question"))
        self.assertIn("has changed", body["error"]["message"])
        self.assertEqual(self.factory.answers, [])

    def test_a_person_who_may_not_answer_learns_who_may(self) -> None:
        browser = self.open_browser(self.open_panel(make_settings(person="visitor")))
        status, body = browser.post(
            "/api/answer", {"question": self.question, "answer": "approve", "basis": COMMIT}
        )
        self.assertEqual((status, body["error"]["fix"]), (403, "Ask one of owner"))

    def test_answers_that_are_not_text_are_refused(self) -> None:
        browser = self.open_browser(self.open_panel())
        for body in (
            {},
            {"question": 1},
            {"question": "q", "note": "x" * 4001},
            {"question": "q", "answer": ["approve"]},
        ):
            self.assertEqual(browser.post("/api/answer", body)[0], 400)

    def test_a_request_shows_its_newest_decisions_first(self) -> None:
        for number in range(600):
            self.factory.decide("request/r-00001", reason=f"reason {number}")
        shown = self.open_browser(self.open_panel()).read("/api/request?id=r-00001")
        self.assertEqual((shown["decisions_total"], len(shown["decisions"])), (600, 500))
        self.assertEqual(shown["decisions"][0]["reason"], "reason 599")
        self.assertEqual([item["id"] for item in shown["questions"]], [self.question])

    def test_strange_names_stay_one_path_part(self) -> None:
        browser = self.open_browser(self.open_panel())
        for name in ("..%2F..%2Fstatus", "a%2Fexplain", "%3Cb%3E", "%0D%0AX%3A1", ""):
            self.assertIn(browser.call("GET", f"/api/request?id={name}")[0], (404, 502))

    def test_evidence_is_named_by_its_content(self) -> None:
        browser = self.open_browser(self.open_panel())
        self.assertEqual(
            browser.call("GET", f"/api/evidence?sha256={SHA256}")[1]["content-type"], "image/png"
        )
        self.factory.files[SHA256] = b"<script>alert(1)</script>"
        self.assertEqual(
            browser.call("GET", f"/api/evidence?sha256={SHA256}")[1]["content-type"],
            "text/plain; charset=utf-8",
        )
        self.assertEqual(browser.call("GET", "/api/evidence?sha256=../state")[0], 400)
        self.assertEqual(browser.call("GET", f"/api/evidence?sha256={'d' * 64}")[0], 404)

    def test_a_missing_report_is_told_apart_from_an_empty_one(self) -> None:
        browser = self.open_browser(self.open_panel())
        self.assertIsNone(browser.read("/api/cost")["report"])
        self.assertIsNone(browser.read("/api/capacity")["quota"])
        self.factory.reports["cost"] = {"total": 0}
        self.assertEqual(browser.read("/api/cost")["report"], {"total": 0})

    def test_a_change_reaches_a_waiting_page(self) -> None:
        browser = self.open_browser(self.open_panel())
        seen, answers = browser.read("/api/live")["revision"], []
        page = threading.Thread(
            target=lambda: answers.append(browser.read(f"/api/live?seen={seen}&wait_s=10"))
        )
        page.start()
        self.factory.add(make_request(1, "gate"))
        self.factory.decide("request/r-00001", "move:gate")
        started = time.monotonic()
        page.join()
        self.assertNotEqual(answers[0]["revision"], seen)
        self.assertLess(time.monotonic() - started, 5)

    def test_the_page_goes_on_after_the_coordinator_restarts(self) -> None:
        panel = self.open_panel()
        browser = self.open_browser(panel)
        self.factory.stop()
        self.wait_until(lambda: panel.mirror.view.problem)
        live = browser.read("/api/live")
        self.assertIn("is `astronous start` running?", live["problem"])
        self.assertEqual(browser.read("/api/requests")["total"], 1)
        self.assertEqual(browser.call("GET", "/api/request?id=r-00001")[0], 502)
        self.factory.add(make_request(2))
        self.factory.start()
        self.wait_until(lambda: not panel.mirror.view.problem)
        self.assertEqual(browser.read("/api/requests")["total"], 2)

    def test_a_login_and_a_page_survive_a_restart_of_the_panel(self) -> None:
        first = Panel(make_settings(), self.connect(), self.home, lambda: self.now)
        with first:
            browser = self.open_browser(first)
            seen, port = browser.read("/api/live")["revision"], first.port
        self.open_panel(make_settings(listen=f"127.0.0.1:{port}"))
        self.assertNotEqual(browser.read(f"/api/live?seen={seen}")["revision"], seen)

    def test_an_answer_that_is_not_understood_is_a_problem_and_not_an_end(self) -> None:
        panel = self.open_panel()
        good, self.factory.status = self.factory.status, {"machines": 3}
        with self.assertLogs("astronous.interface.panel.mirror", "ERROR"):
            self.factory.decide("request/r-00001")
            self.wait_until(lambda: panel.mirror.view.problem)
        self.factory.status = good
        self.wait_until(lambda: not panel.mirror.view.problem)

    def test_ten_thousand_requests_stay_quick(self) -> None:
        self.factory.add(
            *(make_request(number, "main" if number % 3 else "build") for number in range(10_000))
        )
        browser = self.open_browser(self.open_panel())
        for path in (
            "/api/now",
            "/api/requests",
            "/api/requests?offset=9000&text=9",
            "/api/requests?stage=build",
        ):
            started = time.monotonic()
            status, _, content = browser.call("GET", path)
            self.assertEqual(status, 200)
            self.assertLess(time.monotonic() - started, 0.5, path)
            self.assertLess(len(content), 100_000, path)


class CommandTest(PanelTest):
    def run_command(self, *arguments: str) -> tuple[int, str, str]:
        output, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            status = cli.main(arguments, {"ASTRONOUS_HOME": str(self.home)})
        return status, output.getvalue(), errors.getvalue()

    def configure(self) -> None:
        (self.home / "secrets").mkdir()
        for name in ("worker", "operator"):
            (self.home / "secrets" / name).write_text(f"secret-of-the-{name}\n", encoding="utf-8")
            (self.home / "secrets" / name).chmod(0o600)
        listen = f"127.0.0.1:{self.factory.port}"
        (self.home / "astronous.yaml").write_text(
            f"version: 1\nfactory: {{listen: '{listen}'}}\n", encoding="utf-8"
        )

    def test_link_prints_a_login_for_the_running_panel(self) -> None:
        panel = self.open_panel()
        status, output, _ = self.run_command("link")
        self.assertEqual(status, 0)
        self.assertTrue(output.startswith("http://127.0.0.1:7411/#enter="))
        self.assertIsNotNone(panel.sessions.enter(output.strip().partition("=")[2]))

    def test_without_a_factory_the_command_says_so(self) -> None:
        status, _, errors = self.run_command("serve")
        self.assertEqual(status, 2)
        self.assertIn("astronous.yaml", errors)

    def start_process(self) -> tuple["subprocess.Popen[str]", str]:
        """Run the real command; return it with the link it printed."""
        self.configure()
        (self.home / "config").mkdir()
        (self.home / "config" / "panel.yaml").write_text(
            "listen: 127.0.0.1:0\nperson: owner\n", encoding="utf-8"
        )
        process = self.run_module("astronous.interface.panel", self.home)
        assert process.stdout is not None
        process.stdout.readline()
        return process, process.stdout.readline().strip()

    def run_module(self, module: str, home: Path, *arguments: str) -> "subprocess.Popen[str]":
        """Start a command as a person would: with the encoding of the system, and able to get Ctrl+Break alone."""
        process = subprocess.Popen(
            [sys.executable, "-m", module, *arguments],
            env={**os.environ, "ASTRONOUS_HOME": str(home), "PYTHONUTF8": "0"},
            encoding="utf-8",
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        )
        self.addCleanup(lambda: process.poll() is None and (process.kill(), process.communicate()))
        return process

    def ask_to_stop(self, process: "subprocess.Popen[str]") -> None:
        process.send_signal(getattr(signal, "CTRL_BREAK_EVENT", signal.SIGTERM))

    def test_the_command_serves_the_factory_until_it_is_asked_to_stop(self) -> None:
        self.factory.add(make_request(1))
        process, link = self.start_process()
        browser = Browser(int(link.partition("/#")[0].rpartition(":")[2]))
        self.assertEqual(browser.enter(link), 200)
        self.wait_until(lambda: browser.read("/api/requests")["total"] == 1)
        self.ask_to_stop(process)
        rest, errors = process.communicate(timeout=20)
        self.assertEqual((process.returncode, errors), (0, ""))
        self.assertNotIn(SECRET, link + rest)

    def test_the_factory_starts_answers_the_panel_and_ends_when_asked(self) -> None:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        home = self.home / "factory"
        text = example("library").replace(
            "version: 1\n", f"version: 1\nfactory: {{listen: '127.0.0.1:{port}'}}\n", 1
        )
        make_home(home, text)
        process = self.run_module("astronous.cli", home, "start")
        assert process.stdout is not None
        banner = process.stdout.readline()
        self.assertIn(f"coordinator on 127.0.0.1:{port}", banner)
        with Panel(make_settings(), cli.connect(home), home) as panel:
            self.wait_until(lambda: not panel.mirror.view.problem)
            browser = self.open_browser(panel)
            self.assertEqual(browser.call("GET", "/api/now")[0], 200)
        self.ask_to_stop(process)
        rest, errors = process.communicate(timeout=20)
        self.assertEqual((process.returncode, errors), (0, ""))
        self.assertIn("coordinator stopped", rest)

    def test_a_link_survives_a_killed_panel(self) -> None:
        process, link = self.start_process()
        process.kill()
        process.communicate(timeout=20)
        with Panel(make_settings(), self.connect(), self.home) as panel:
            self.assertEqual(Browser(panel.port).enter(link), 200)


class ContentTest(PanelTest):
    def test_text_of_agents_travels_as_data(self) -> None:
        hostile = "</script><img src=x onerror=alert(1)>‮\ud800"
        self.factory.add(make_request(1, title=hostile))
        browser = self.open_browser(self.open_panel())
        _, headers, content = browser.call("GET", "/api/requests")
        self.assertEqual(headers["content-type"], "application/json; charset=utf-8")
        self.assertIn("onerror", json.loads(content)["items"][0]["title"])


if __name__ == "__main__":
    unittest.main()
