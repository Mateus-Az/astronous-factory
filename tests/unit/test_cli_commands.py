"""Commands that talk to the coordinator, against a small server on a free local port."""

import hashlib
import json
import socket
import sys
import threading
import types
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any
from unittest import mock

from astronous.cli import remote, render
from astronous.config import load
from tests.unit.test_cli_home import CommandTest, example, make_home


class _Handler(BaseHTTPRequestHandler):
    server: "_Server"

    def do_GET(self) -> None:
        self._answer(None)

    def do_POST(self) -> None:
        self._answer(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))

    def do_PUT(self) -> None:
        self._answer(self.rfile.read(int(self.headers["Content-Length"])))

    def _answer(self, body: Any) -> None:
        self.server.seen.append((self.command, self.path, body, self.headers["Authorization"]))
        status, answer = self.server.answer
        content = answer if isinstance(answer, bytes) else json.dumps(answer).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def log_message(self, *_arguments: Any) -> None:
        pass


class _Server(HTTPServer):
    answer: tuple[int, Any] = (200, {})

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.seen: list[tuple[str, str, Any, str]] = []


class RemoteCommandTest(CommandTest):
    def setUp(self) -> None:
        super().setUp()
        self.server = _Server()
        self.addCleanup(self.server.server_close)
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)
        self.use_port(self.server.server_port)

    def use_port(self, port: int) -> None:
        make_home(self.home, example("web-site").replace(":7410", f":{port}"))

    def ask(self, answer: Any, *arguments: str) -> tuple[str, tuple[str, str, Any, str]]:
        self.server.answer = (200, answer)
        code, text, errors = self.run_command(*arguments)
        self.assertEqual((code, errors), (0, ""))
        return text, self.server.seen[-1]


class PromptTest(RemoteCommandTest):
    def test_the_prompt_is_printed_as_it_is_and_sizes_add_up(self) -> None:
        found = {"job": {}, "machine": "machine-a", "settings": {}}
        with mock.patch("astronous.worker.preview.preview_prompt", return_value="# Role\n"):
            text, sent = self.ask(found, "prompt", "cart", "--role", "builder")
            table, _ = self.ask(found, "prompt", "cart", "--role", "builder", "--sizes")
        self.assertEqual(text, "# Role\n")
        self.assertEqual(sent[:2], ("GET", "/v1/requests/cart/prompt?role=builder&provider="))
        self.assertEqual(table.split()[-2:], ["total", "7"])


class SubmitTest(RemoteCommandTest):
    def test_request_arrives_exactly_as_it_was_written(self) -> None:
        title, text = "-; $(touch x) `id`\n../..", "{model} ☃"
        arguments = (
            "submit",
            "web-shop",
            "--text",
            text,
            "--done-when",
            "it works",
            "--done-when",
            "it has a test",
            "--area",
            "src/ui",
            "--area",
            "src/api",
        )
        answer, seen = self.ask(
            {"id": "r-1", "stage": "queue"},
            *arguments,
            "--after",
            "r-0",
            "--priority",
            "2",
            "--id",
            "k1",
            "--",
            title,
        )
        self.assertEqual(answer, "r-1 is in queue\n")
        body = {
            "project": "web-shop",
            "title": title,
            "text": text,
            "done_when": "it works\nit has a test",
            "areas": ["src/ui", "src/api"],
            "depends_on": ["r-0"],
            "priority": 2,
            "risk": "",
            "request_id": "k1",
            "hold": False,
        }
        secret = (self.home / "secrets" / "operator").read_text().strip()
        self.assertEqual(seen, ("POST", "/v1/requests", body, f"Bearer {secret}"))

    def test_a_request_without_areas_is_warned_about(self) -> None:
        self.server.answer = (200, {"id": "r-1", "stage": "queue"})
        code, _, errors = self.run_command("submit", "web-shop", "Title", "--done-when", "x")
        self.assertEqual(code, 0)
        self.assertRegex(errors, r"^warning: no --area: .*one at a time.*\n$")

    def test_lost_answer_tells_how_to_send_again_without_a_second_request(self) -> None:
        with socket.socket() as unused:
            unused.bind(("127.0.0.1", 0))
            self.use_port(unused.getsockname()[1])
            code, _, errors = self.run_command("submit", "web-shop", "Title", "--done-when", "x")
        self.assertEqual(code, 1)
        self.assertIn("is `astronous start` running?", errors)
        self.assertRegex(errors, r"add: --id r-[0-9a-f]{10}")

    def test_refusal_shows_the_message_and_the_fix(self) -> None:
        self.server.answer = (
            429,
            {"error": {"code": "full", "message": "the queue is full", "fix": "raise queued_requests"}},
        )
        code, text, errors = self.run_command("submit", "web-shop", "Title", "--done-when", "x")
        self.assertEqual((code, text), (1, ""))
        self.assertTrue(errors.startswith("the queue is full; raise queued_requests\n"))

    def test_another_program_on_the_port_gives_a_message(self) -> None:
        for content in (b"<html>", b"[]"):
            self.server.answer = (200, content)
            code, _, errors = self.run_command("status")
            self.assertEqual(code, 1)
            self.assertIn("not", errors)

    def test_attached_files_are_sent_first_and_named_in_the_request(self) -> None:
        shot = self.home / "shot.png"
        shot.write_bytes(b"picture")
        sha256 = hashlib.sha256(b"picture").hexdigest()
        arguments = ("submit", "web-shop", "t", "--done-when", "y", "--area", "src", "--attach", str(shot))
        _, (_, _, body, _) = self.ask({}, *arguments)
        self.assertEqual(body["attachments"], [{"name": "shot.png", "sha256": sha256}])
        self.assertEqual(self.server.seen[0][:3], ("PUT", f"/v1/attachments/{sha256}", b"picture"))

    def test_attachment_over_the_limit_is_refused_before_anything_is_sent(self) -> None:
        shot = self.home / "shot.png"
        shot.write_bytes(b"picture")
        with mock.patch.object(remote, "MAX_ATTACHMENT_BYTES", 4):
            code, _, errors = self.run_command(
                "submit", "web-shop", "t", "--done-when", "y", "--attach", str(shot)
            )
        self.assertNotEqual(code, 0)
        self.assertIn("up to 4 bytes", errors)
        self.assertEqual(self.server.seen, [])


class LookTest(RemoteCommandTest):
    def test_status_shows_places_machines_and_the_oldest_wait(self) -> None:
        status = {
            "now": 10_000,
            "agents": {"used": 3, "limit": 10},
            "requests": {"build": 3, "queue": 7},
            "questions": 1,
            "oldest_wait": {
                "id": "r-4",
                "stage": "queue",
                "since": 2_740,
                "reason": "account:account-a is full (3)",
            },
            "machines": [{"id": "machine-a", "state": "active", "seen_at": 9_995}],
            "accounts": [{"id": "account-a", "state": "paused", "reason": "quota"}],
        }
        text, seen = self.ask(status, "status")
        self.assertEqual(seen[:2], ("GET", "/v1/status"))
        for expected in (
            "3 of 10",
            "3 build, 7 queue",
            "r-4, 2h 1m in queue: account:account-a is full (3)",
            "machine-a  active  5s",
            "account-a  paused  quota",
        ):
            self.assertIn(expected, text)

    def test_status_of_one_request_cannot_reach_another_route(self) -> None:
        text, seen = self.ask(
            {"id": "r-1", "stage": "gate", "jobs": [{"kind": "command", "status": "leased"}]},
            "status",
            "../status?x=1",
        )
        self.assertEqual(seen[1], "/v1/requests/..%2Fstatus%3Fx%3D1")
        self.assertIn("stage    gate", text)

    def test_list_is_filtered_and_says_when_there_is_more(self) -> None:
        page = {
            "items": [{"id": "r-1", "stage": "build", "project": "web-shop", "title": "Dark mode"}],
            "next": "r-1",
        }
        text, seen = self.ask(page, "status", "--stage", "build")
        self.assertEqual(seen[1], "/v1/requests?stage=build")
        self.assertIn("there are more", text)

    def test_why_gives_rule_facts_and_reason(self) -> None:
        found = {
            "items": [
                {
                    "at": 1,
                    "rule": "R13",
                    "action": "move rework",
                    "reason": "gate.result is failed",
                    "facts": {"gate.result": "failed"},
                }
            ]
        }
        text, seen = self.ask(found, "why", "r-1")
        self.assertEqual(seen[1], "/v1/requests/r-1/explain")
        self.assertIn(
            "R13  move rework\n    because gate.result is failed\n    facts: gate.result = failed", text
        )

    def test_replay_names_only_the_decisions_that_differ(self) -> None:
        items = [
            {"at": 1, "subject": "request/r-1", "rules": [rule], "same": same}
            for rule, same in (("R1", True), ("R6", False))
        ]
        text, seen = self.ask({"items": items}, "replay", "r-1")
        self.assertEqual(seen[1], "/v1/requests/r-1/replay")
        self.assertIn("request/r-1  R6  DECIDES DIFFERENTLY NOW\n1 of 2", text)
        self.assertNotIn("R1 ", text)

    def test_why_puts_the_decisions_of_its_batch_where_they_happened(self) -> None:
        own = [{"at": at, "rule": "R1", "action": action} for at, action in ((1, "first"), (3, "last"))]
        shared = [{"at": 2, "rule": "B17", "action": "reject", "subject": "batch/b-1"}]
        text, _ = self.ask({"items": own, "batches": shared}, "why", "r-1")
        self.assertRegex(text, r"(?s)first.*B17  batch/b-1  reject.*last")

    def test_empty_answers_are_said_not_shown_as_errors(self) -> None:
        for command in (
            ("status",),
            ("why", "r-1"),
            ("questions",),
            ("status", "r-1"),
            ("status", "--project", "x"),
        ):
            with self.subTest(command):
                self.assertTrue(self.ask({}, *command)[0].strip())

    def test_control_characters_from_outside_do_not_reach_the_terminal(self) -> None:
        text = render.request({"id": "r-1", "title": "a\x1b[2Jb"}, 0.0)
        self.assertNotIn("\x1b", text)


class DecideTest(RemoteCommandTest):
    def test_edit_sends_only_what_was_given(self) -> None:
        arguments = ("edit", "r-1", "--area", "src/ui", "--done-when", "a", "--done-when", "b", "--after", "")
        _, seen = self.ask({"version": 7}, *arguments, "--by", "ana")
        body = {"done_when": "a\nb", "areas": ["src/ui"], "depends_on": [], "version": 7, "by": "ana"}
        self.assertEqual(seen[:3], ("POST", "/v1/requests/r-1/edit", body))

    def test_note_sends_the_text_and_its_author_and_status_shows_it(self) -> None:
        _, seen = self.ask({}, "note", "r-1", "not that file", "--by", "ana")
        body = {"text": "not that file", "by": "ana"}
        self.assertEqual(seen[:3], ("POST", "/v1/requests/r-1/note", body))
        shown = render.request({"id": "r-1", "notes": [{"by": "ana", "text": "a\x1b[2Jb"}]}, 0.0)
        self.assertIn("note     ana: a [2Jb", shown)

    def test_cancel_names_the_version_it_is_about(self) -> None:
        _, seen = self.ask({"version": 7}, "cancel", "r-1", "--reason", "not needed")
        self.assertEqual(
            seen[:3], ("POST", "/v1/requests/r-1/cancel", {"version": 7, "reason": "not needed"})
        )

    def test_hold_names_the_version_the_reason_and_who_holds(self) -> None:
        _, seen = self.ask({"version": 7}, "hold", "r-1", "--reason", "later", "--by", "ana")
        body = {"version": 7, "reason": "later", "by": "ana"}
        self.assertEqual(seen[:3], ("POST", "/v1/requests/r-1/hold", body))

    def test_release_names_the_version_and_who_releases(self) -> None:
        _, seen = self.ask({"version": 7}, "release", "r-1", "--by", "ana")
        self.assertEqual(seen[:3], ("POST", "/v1/requests/r-1/release", {"version": 7, "by": "ana"}))

    def test_submit_with_hold_asks_to_park_the_request(self) -> None:
        _, seen = self.ask(
            {"id": "r-1", "stage": "backlog"},
            "submit",
            "web-shop",
            "t",
            "--done-when",
            "x",
            "--area",
            "src",
            "--hold",
        )
        self.assertIs(seen[2]["hold"], True)

    def test_question_shows_the_command_that_answers_what_was_shown(self) -> None:
        item = {
            "id": "q-3",
            "purpose": "approve_batch",
            "subject": "batch/b-1",
            "basis": "a1b2",
            "text": "Merge?",
            "options": ["approve", "reject"],
        }
        text, _ = self.ask({"items": [item]}, "questions")
        self.assertIn("astronous answer q-3 approve|reject --basis=a1b2", text)

    def test_answer_carries_the_commit_shown_and_the_person(self) -> None:
        _, seen = self.ask({}, "answer", "q-3", "approve", "--basis=a1b2", "--by", "owner", "--note", "fine")
        self.assertEqual(
            seen[:3],
            (
                "POST",
                "/v1/questions/q-3/answer",
                {"answer": "approve", "by": "owner", "basis": "a1b2", "note": "fine"},
            ),
        )

    def test_answer_without_the_commit_shown_is_refused_before_it_is_sent(self) -> None:
        code, _, errors = self.run_command("answer", "q-3", "approve")
        self.assertEqual((code, self.server.seen), (2, []))
        self.assertIn("--basis", errors)

    def test_pause_and_resume_reach_the_right_route(self) -> None:
        routes = {
            ("pause", "account"): "/v1/accounts/x-1/pause",
            ("resume", "account"): "/v1/accounts/x-1/resume",
            ("pause", "machine"): "/v1/machines/x-1/drain",
            ("resume", "machine"): "/v1/machines/x-1/resume",
        }
        for (command, kind), route in routes.items():
            with self.subTest(route):
                _, seen = self.ask({}, command, kind, "x-1", "--reason", "quota", "--by", "owner")
                self.assertEqual(seen[:3], ("POST", route, {"reason": "quota", "by": "owner"}))

    def test_reload_lists_what_changed(self) -> None:
        text, seen = self.ask(
            {"changes": ["projects.web-shop.weight: 1 -> 2"], "warnings": []}, "reload", "--by", "owner"
        )
        self.assertEqual(seen[1:3], ("/v1/config/reload", {"by": "owner"}))
        self.assertEqual(text, "projects.web-shop.weight: 1 -> 2\n")

    def test_activate_names_the_exact_version_of_the_flow(self) -> None:
        make_home(
            self.home,
            example("game").replace(
                "  limits: {agents: 12",
                f"  listen: 127.0.0.1:{self.server.server_port}\n  limits: {{agents: 12",
            ),
        )
        _, seen = self.ask({}, "activate", "careful", "--by", "owner")
        expected = load(self.home / "astronous.yaml").configuration.flows["careful"].hash
        self.assertEqual(seen[1:3], (f"/v1/flows/{expected}/activate", {"by": "owner"}))
        self.assertIn('unknown flow "carful"', self.run_command("activate", "carful")[2])

    def test_person_can_pause_while_the_rest_of_the_file_is_broken(self) -> None:
        path = self.home / "astronous.yaml"
        path.write_text(path.read_text() + "\nprojectz: {}\n")
        self.ask({}, "pause", "account", "account-a", "--reason", "quota")


class ProcessTest(CommandTest):
    """`start` and `worker` only check, wire and wait; the real processes have their own tests."""

    def run_with(self, module: str, parts: dict[str, Any], *arguments: str) -> tuple[int, str, str]:
        fake = types.ModuleType(module)
        fake.__dict__.update(parts)
        with mock.patch.dict(sys.modules, {module: fake}), mock.patch("signal.signal") as install:
            result = self.run_command(*arguments)
        self.assertEqual(install.called, result[0] == 0)
        return result

    def test_start_checks_the_configuration_first(self) -> None:
        serve = mock.Mock()
        make_home(self.home, "version: 2")
        self.assertEqual(self.run_with("astronous.coordinator.service", {"serve": serve}, "start")[0], 1)
        serve.assert_not_called()
        make_home(self.home, example("web-site"))
        code, text, _ = self.run_with("astronous.coordinator.service", {"serve": serve}, "start")
        loaded, home, stop = serve.call_args.args
        self.assertEqual((code, home, stop.is_set()), (0, self.home, False))
        self.assertEqual(list(loaded.configuration.projects), ["web-shop"])
        self.assertIn("coordinator on 127.0.0.1:7410", text)

    def test_worker_needs_no_configuration_of_its_own(self) -> None:
        run, settings = mock.Mock(), mock.Mock()
        parts = {"run": run, "WorkerSettings": settings}
        code, _, _ = self.run_with("astronous.worker.service", parts, "worker", "machine-a")
        self.assertEqual(code, 0)
        settings.assert_called_once_with(
            "machine-a", "http://127.0.0.1:7410", self.home / "secrets" / "worker", self.home
        )

    def test_worker_uses_the_address_of_its_home_unless_told_another(self) -> None:
        make_home(self.home, example("web-site").replace("127.0.0.1:7410", "127.0.0.1:7433"))
        for extra, url in (((), "http://127.0.0.1:7433"), (("--url", "http://other:1"), "http://other:1")):
            settings = mock.Mock()
            parts = {"run": mock.Mock(), "WorkerSettings": settings}
            self.run_with("astronous.worker.service", parts, "worker", "machine-a", *extra)
            self.assertEqual(settings.call_args.args[1], url)


class AgeTest(unittest.TestCase):
    def test_age_keeps_the_two_largest_units(self) -> None:
        cases = ((0, "0s"), (59, "59s"), (3_660, "1h 1m"), (90_061, "1d 1h"), (-5, "0s"))
        self.assertEqual([render.age(seconds) for seconds, _ in cases], [text for _, text in cases])
