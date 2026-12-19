"""Behavior of notices: once per reason, grouping, quiet hours, escalation, safe text, channels and the command line."""

import contextlib
import http.server
import io
import json
import os
import random
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any

from astronous.common.errors import AdapterError, ConfigError, StateError
from astronous.observability.notices import channels, service, store
from astronous.observability.notices import safe_text as scrub
from astronous.observability.notices.cli import main, parse_matters
from astronous.observability.notices.compose import render
from astronous.observability.notices.decide import plan
from astronous.observability.notices.model import (
    Delivery,
    Item,
    Ledger,
    Matter,
    Message,
    Person,
    QuietHours,
    Rules,
)
from astronous.observability.notices.quiet import is_quiet
from astronous.observability.notices.settings import Settings, load_settings
from astronous.observability.notices.store import Layout

ROOT = Path(__file__).resolve().parents[2]
RULES = Rules(60, 10, 160, 3, 20, 60, 3600, 86400, "")
HOUR = 3600.0
NOON = 12 * HOUR


def person(name: str, **changes: Any) -> Person:
    return replace(Person(name, ("desk",), None, "", 7200.0), **changes)


PEOPLE = {"ana": person("ana", escalate_to="bo"), "bo": person("bo", escalate_to="cy"), "cy": person("cy")}


def matter(reason: str = "approval:r-1", owner: str = "ana", **changes: Any) -> Matter:
    return replace(Matter(reason, owner, "web-shop", "Approve the change", False, NOON), **changes)


class RecordingChannel:
    def __init__(self, name: str = "desk", fail: bool = False) -> None:
        self.name, self.fail, self.messages = name, fail, list[Message]()

    def send(self, message: Message) -> None:
        if self.fail:
            raise AdapterError(f"{self.name} is down")
        self.messages.append(message)


def settings_with(
    channel_list: list[RecordingChannel], rules: Rules = RULES, people: dict[str, Person] | None = None
) -> Settings:
    chosen = people or {
        name: replace(p, channels=tuple(c.name for c in channel_list)) for name, p in PEOPLE.items()
    }
    return Settings(rules, chosen, {channel.name: channel for channel in channel_list}, 100)


class ScrubTest(unittest.TestCase):
    def test_secrets_are_hidden(self) -> None:
        secrets = [
            "password=hunter2 failed",
            "token: abc123def456 expired",
            "Authorization: Bearer abcdefghijklmnop",
            "key AKIA" + "ABCDEFGHIJKLMNOP leaked",
            "ghp_" + "a" * 30,
            "https://" + "user:pass@" + "host.example.org/x",
            "https://host.example.org/x?token=abc123&page=2",
            "sha " + "ab12" * 16,
            "-----BEGIN RSA " + "PRIVATE KEY-----\nMIIEow\n-----END RSA " + "PRIVATE KEY-----",
            "jwt eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dBjftJeZ4CVPmB92K27uhbUJU1p1r",
            "sk-" + "x" * 24,
            "Basic dXNlcjpwYXNzd29yZA==",
        ]
        for text in secrets:
            with self.subTest(text=text[:30]):
                result = scrub.scrub(text, 300)
                self.assertIn(scrub.HIDDEN, result)
                for leaked in (
                    "hunter2",
                    "abc123def456",
                    "abcdefghijklmnop",
                    "AKIAABCDEFGH",
                    "pass@",
                    "dBjftJeZ",
                    "dXNlcjpw",
                    "MIIEow",
                ):
                    self.assertNotIn(leaked, result)

    def test_code_is_removed_and_prose_is_kept(self) -> None:
        text = "Review needed.\n```python\nsecret_value = compute()\n```\nUse `rm -rf build` first.\n    indented = 1\n$ make test\nint x = 1;\nThanks"
        self.assertEqual(scrub.scrub(text, 300), "Review needed. Use first. Thanks")

    def test_unclosed_fence_hides_the_rest(self) -> None:
        self.assertEqual(scrub.scrub("Look\n```\nprint(1)\nmore", 100), "Look")

    def test_text_is_one_line_clean_and_short(self) -> None:
        result = scrub.scrub("a\x1b[31m   b\n\n" + "word " * 100, 40)
        self.assertEqual(len(result), 40)
        self.assertNotIn("\x1b", result)
        self.assertTrue(result.endswith("..."))

    def test_plain_sentences_pass_unchanged(self) -> None:
        sentence = "Approve the merge of request r-12 for web-shop"
        self.assertEqual(scrub.scrub(sentence, 100), sentence)


class QuietHoursTest(unittest.TestCase):
    def test_window_across_midnight_and_offset(self) -> None:
        quiet = QuietHours(22 * 60, 7 * 60, 0)
        self.assertTrue(is_quiet(quiet, 23 * HOUR))
        self.assertTrue(is_quiet(quiet, 6.5 * HOUR))
        self.assertFalse(is_quiet(quiet, 7 * HOUR))
        self.assertFalse(is_quiet(quiet, NOON))
        shifted = QuietHours(22 * 60, 7 * 60, -180)
        self.assertTrue(is_quiet(shifted, 1 * HOUR + 600))
        self.assertFalse(is_quiet(shifted, 11 * HOUR))

    def test_same_day_window_and_no_window(self) -> None:
        lunch = QuietHours(12 * 60, 13 * 60, 0)
        self.assertEqual([is_quiet(lunch, h * HOUR) for h in (11, 12, 12.9, 13)], [False, True, True, False])
        self.assertFalse(is_quiet(None, NOON))


class PlanTest(unittest.TestCase):
    def run_plan(
        self,
        matters: list[Matter],
        ledger: Ledger,
        now: float,
        people: dict[str, Person] | None = None,
        rules: Rules = RULES,
    ):
        return plan(matters, ledger, people or PEOPLE, rules, now)

    def sent(self, ledger: Ledger, now: float, who: str = "ana") -> Ledger:
        from astronous.observability.notices.service import _delivered

        return Ledger({r: _delivered(e, who, now) for r, e in ledger.entries.items()})

    def test_a_matter_waits_for_the_grouping_window_then_is_told_once(self) -> None:
        first = self.run_plan([matter()], Ledger(), NOON)
        self.assertEqual((first.deliveries, first.held), ((), ("approval:r-1",)))
        due = self.run_plan([matter()], first.ledger, NOON + 60)
        self.assertEqual([i.reason for i in due.deliveries[0].items], ["approval:r-1"])
        told = self.sent(due.ledger, NOON + 60)
        again = self.run_plan([matter()], told, NOON + 3000)
        self.assertEqual((again.deliveries, again.held), ((), ()))

    def test_matters_for_one_person_become_one_delivery(self) -> None:
        many = [matter(f"q:{n}", since=NOON + n) for n in range(4)] + [matter("q:other", owner="bo")]
        decided = self.run_plan(many, plan(many, Ledger(), PEOPLE, RULES, NOON).ledger, NOON + 60)
        self.assertEqual({d.person: len(d.items) for d in decided.deliveries}, {"ana": 4, "bo": 1})

    def test_an_urgent_matter_skips_the_window_and_takes_the_group_with_it(self) -> None:
        decided = self.run_plan([matter("a"), matter("b", urgent=True)], Ledger(), NOON)
        self.assertEqual([i.reason for i in decided.deliveries[0].items], ["b", "a"])
        self.assertTrue(decided.deliveries[0].urgent)

    def test_quiet_hours_hold_normal_matters_and_let_urgent_ones_through(self) -> None:
        sleeping = {**PEOPLE, "ana": person("ana", quiet=QuietHours(22 * 60, 7 * 60, 0))}
        night = 23 * HOUR
        seen = plan(
            [matter("a", since=night), matter("b", urgent=True, since=night)],
            Ledger(),
            sleeping,
            RULES,
            night - 100,
        )
        decided = plan(
            [matter("a", since=night), matter("b", urgent=True, since=night)],
            seen.ledger,
            sleeping,
            RULES,
            night,
        )
        self.assertEqual([i.reason for d in decided.deliveries for i in d.items], ["b"])
        self.assertEqual(decided.held, ("a",))
        morning = plan([matter("a", since=night)], decided.ledger, sleeping, RULES, 24 * HOUR + 7 * HOUR)
        self.assertEqual([i.reason for d in morning.deliveries for i in d.items], ["a"])

    def test_nobody_answering_escalates_to_the_next_person_until_the_limit(self) -> None:
        ledger = self.run_plan([matter(urgent=True)], Ledger(), NOON).ledger
        ledger = self.sent(ledger, NOON)
        self.assertEqual(self.run_plan([matter(urgent=True)], ledger, NOON + 7199).deliveries, ())
        step = self.run_plan([matter(urgent=True)], ledger, NOON + 7200)
        self.assertEqual(
            (step.deliveries[0].person, step.deliveries[0].items[0].escalated_from), ("bo", "ana")
        )
        ledger = self.sent(step.ledger, NOON + 7200, "bo")
        step = self.run_plan([matter(urgent=True)], ledger, NOON + 14400)
        self.assertEqual(step.deliveries[0].person, "cy")
        ledger = self.sent(step.ledger, NOON + 14400, "cy")
        self.assertEqual(self.run_plan([matter(urgent=True)], ledger, NOON + 90000).deliveries, ())

    def test_escalation_loops_stop_at_max_level(self) -> None:
        loop = {
            "ana": person("ana", escalate_to="bo", escalate_after_s=10),
            "bo": person("bo", escalate_to="ana", escalate_after_s=10),
        }
        ledger = self.run_plan([matter(urgent=True)], Ledger(), NOON, loop).ledger
        ledger, now, who, told = self.sent(ledger, NOON), NOON, "ana", 1
        for _ in range(10):
            now += 20
            step = self.run_plan([matter(urgent=True)], ledger, now, loop)
            if not step.deliveries:
                break
            told += 1
            who = step.deliveries[0].person
            ledger = self.sent(step.ledger, now, who)
        self.assertEqual(told, RULES.max_level + 1)

    def test_a_matter_that_disappears_and_returns_soon_is_not_told_again_but_later_it_is(self) -> None:
        ledger = self.sent(
            self.run_plan([matter()], Ledger(), NOON, rules=replace(RULES, group_window_s=0)).ledger, NOON
        )
        gone = self.run_plan([], ledger, NOON + 100).ledger
        back = self.run_plan([matter()], gone, NOON + 200)
        self.assertEqual(back.deliveries, ())
        far = NOON + 300 + RULES.forget_after_s
        forgotten = self.run_plan([], self.run_plan([], back.ledger, NOON + 300).ledger, far)
        self.assertEqual(forgotten.ledger.entries, {})
        fresh = self.run_plan([matter()], forgotten.ledger, far + 1, rules=replace(RULES, group_window_s=0))
        self.assertEqual(len(fresh.deliveries), 1)

    def test_a_matter_given_to_someone_else_is_a_new_matter(self) -> None:
        ledger = self.sent(
            self.run_plan([matter()], Ledger(), NOON, rules=replace(RULES, group_window_s=0)).ledger, NOON
        )
        moved = self.run_plan([matter(owner="cy")], ledger, NOON + 10, rules=replace(RULES, group_window_s=0))
        self.assertEqual(moved.deliveries[0].person, "cy")

    def test_unknown_person_goes_to_the_default_or_is_reported(self) -> None:
        orphan = matter(owner="nobody", urgent=True)
        self.assertEqual(self.run_plan([orphan], Ledger(), NOON).unrouted, ("approval:r-1",))
        routed = self.run_plan([orphan], Ledger(), NOON, rules=replace(RULES, default_person="cy"))
        self.assertEqual(routed.deliveries[0].person, "cy")

    def test_a_long_list_is_cut_at_max_items_and_says_how_many_more(self) -> None:
        many = [matter(f"q:{n:03}", since=NOON + n) for n in range(25)]
        decided = self.run_plan(many, Ledger(), NOON, rules=replace(RULES, max_items=10))
        (delivery,) = decided.deliveries
        self.assertEqual((len(delivery.items), delivery.more), (10, 15))
        self.assertIn("and 15 more", render(delivery, NOON, 100).body)
        self.assertIn("25 things wait", render(delivery, NOON, 100).title)

    def test_retry_waits_for_the_backoff(self) -> None:
        from astronous.observability.notices.service import _failed

        ledger = self.run_plan([matter(urgent=True)], Ledger(), NOON).ledger
        failed = Ledger({r: _failed(e, NOON, RULES) for r, e in ledger.entries.items()})
        self.assertEqual(self.run_plan([matter(urgent=True)], failed, NOON + 59).deliveries, ())
        self.assertEqual(len(self.run_plan([matter(urgent=True)], failed, NOON + 60).deliveries), 1)

    def test_same_input_in_any_order_gives_the_same_plan(self) -> None:
        many = [
            matter(f"q:{n}", owner=("ana", "bo", "cy")[n % 3], urgent=n % 4 == 0, since=NOON + n % 7)
            for n in range(30)
        ]
        expected = self.run_plan(many, Ledger(), NOON + 100)
        for seed in range(10):
            self.assertEqual(
                self.run_plan(random.Random(seed).sample(many, len(many)), Ledger(), NOON + 100), expected
            )

    def test_the_same_reason_listed_twice_is_one_matter_whatever_the_order(self) -> None:
        versions = [
            matter(summary="first", since=NOON, urgent=True),
            matter(summary="second", since=NOON + 5, urgent=True),
        ]
        forward = self.run_plan(versions, Ledger(), NOON + 100)
        backward = self.run_plan(versions[::-1], Ledger(), NOON + 100)
        self.assertEqual(forward, backward)
        self.assertEqual(sum(len(d.items) for d in forward.deliveries), 1)

    def test_five_thousand_matters_plan_quickly(self) -> None:
        many = [matter(f"q:{n}", owner=("ana", "bo", "cy")[n % 3], since=NOON + n) for n in range(5000)]
        started = time.monotonic()
        decided = self.run_plan(many, Ledger(), NOON + 100)
        self.assertLess(time.monotonic() - started, 3.0)
        self.assertEqual(sum(len(d.items) + d.more for d in decided.deliveries), 5000)


class RenderTest(unittest.TestCase):
    def test_message_carries_no_secret_and_no_code(self) -> None:
        item = Item(
            "approval:r-1", "web-shop", "Approve: token=abc123 ```rm -rf /``` `curl x`", NOON - 7200, ""
        )
        message = render(Delivery("ana", (item,), 0, False), NOON, 100)
        self.assertEqual(message.title, "1 thing waits for you")
        self.assertNotIn("abc123", message.body)
        self.assertNotIn("rm -rf", message.body)
        self.assertNotIn("curl", message.body)
        self.assertIn("waiting 2 hours", message.body)


class ChannelTest(unittest.TestCase):
    MESSAGE = Message("ana", "1 thing waits for you", "- web-shop: approve", True)

    def test_command_channel_gets_arguments_and_json_without_a_shell(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder, "out.json")
            code = "import sys, json; json.dump([sys.argv[1], sys.stdin.read()], open(sys.argv[2], 'w'))"
            channel = channels.CommandChannel(
                "c", (sys.executable, "-c", code, "{title}; touch x", str(target)), 5.0
            )
            channel.send(self.MESSAGE)
            title, raw = json.loads(target.read_text())
            self.assertEqual(title, "1 thing waits for you; touch x")
            self.assertEqual(json.loads(raw)["person"], "ana")
            self.assertFalse(Path("x").exists())

    def test_command_channel_failure_and_timeout_are_errors(self) -> None:
        with self.assertRaises(AdapterError):
            channels.CommandChannel("c", (sys.executable, "-c", "raise SystemExit(3)"), 5.0).send(
                self.MESSAGE
            )
        with self.assertRaises(AdapterError):
            channels.CommandChannel("c", (sys.executable, "-c", "import time; time.sleep(30)"), 0.3).send(
                self.MESSAGE
            )
        with self.assertRaises(AdapterError):
            channels.CommandChannel("c", ("/nonexistent/notify",), 5.0).send(self.MESSAGE)

    def test_signature_verifies_only_with_the_right_secret_body_and_time(self) -> None:
        signature = channels.sign("s3cret", "1000", b"{}")
        self.assertTrue(channels.verify("s3cret", "1000", b"{}", signature, 1100.0))
        self.assertFalse(channels.verify("other", "1000", b"{}", signature, 1100.0))
        self.assertFalse(channels.verify("s3cret", "1000", b"{ }", signature, 1100.0))
        self.assertFalse(channels.verify("s3cret", "1000", b"{}", signature, 5000.0))
        self.assertFalse(channels.verify("s3cret", "late", b"{}", signature, 1100.0))

    def test_only_https_or_local_http_urls_are_accepted(self) -> None:
        for good in (
            "https://hooks.example.org/x",
            "http://127.0.0.1:9/x",
            "http://localhost/x",
            "http://[::1]:5/x",
        ):
            channels.check_url(good)
        for bad in (
            "http://hooks.example.org/x",
            "ftp://127.0.0.1/x",
            "file:///etc/passwd",
            "https:///x",
            "nonsense",
        ):
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                channels.check_url(bad)


class FakeEndpoint:
    def __init__(self, status: int = 200, redirect: str = "") -> None:
        outer = self
        self.requests: list[tuple[dict[str, str], bytes]] = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers["Content-Length"]))
                outer.requests.append((dict(self.headers), body))
                if redirect:
                    self.send_response(302)
                    self.send_header("Location", redirect)
                else:
                    self.send_response(status)
                self.end_headers()

            def do_GET(self) -> None:
                outer.requests.append((dict(self.headers), b"GET"))
                self.send_response(200)
                self.end_headers()

            def log_message(self, *_: object) -> None:
                return

        self.server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/hook"
        threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        ).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class WebhookTest(unittest.TestCase):
    MESSAGE = ChannelTest.MESSAGE

    def hook(self, endpoint: FakeEndpoint, env: dict[str, str] | None = None) -> channels.WebhookChannel:
        return channels.WebhookChannel(
            "hook",
            endpoint.url,
            "HOOK_SECRET",
            5.0,
            env if env is not None else {"HOOK_SECRET": "s3cret"},
            lambda: 1000.0,
        )

    def test_the_body_is_signed_and_the_receiver_can_verify_it(self) -> None:
        endpoint = FakeEndpoint()
        self.addCleanup(endpoint.close)
        self.hook(endpoint).send(self.MESSAGE)
        headers, body = endpoint.requests[0]
        self.assertTrue(
            channels.verify(
                "s3cret", headers[channels.TIMESTAMP_HEADER], body, headers[channels.SIGNATURE_HEADER], 1000.0
            )
        )
        self.assertEqual(json.loads(body)["title"], "1 thing waits for you")

    def test_error_status_missing_secret_and_unreachable_endpoint_are_errors(self) -> None:
        broken = FakeEndpoint(status=500)
        self.addCleanup(broken.close)
        with self.assertRaises(AdapterError):
            self.hook(broken).send(self.MESSAGE)
        with self.assertRaises(AdapterError) as missing:
            self.hook(broken, {}).send(self.MESSAGE)
        self.assertIn("HOOK_SECRET", str(missing.exception))
        down = FakeEndpoint()
        down.close()
        with self.assertRaises(AdapterError):
            self.hook(down).send(self.MESSAGE)

    def test_a_redirect_is_not_followed(self) -> None:
        target = FakeEndpoint()
        self.addCleanup(target.close)
        moved = FakeEndpoint(redirect=target.url)
        self.addCleanup(moved.close)
        with self.assertRaises(AdapterError):
            self.hook(moved).send(self.MESSAGE)
        self.assertEqual(target.requests, [])

    def test_the_secret_never_appears_in_the_request(self) -> None:
        endpoint = FakeEndpoint()
        self.addCleanup(endpoint.close)
        self.hook(endpoint).send(self.MESSAGE)
        headers, body = endpoint.requests[0]
        self.assertNotIn("s3cret", json.dumps(headers) + body.decode())


class ServiceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.layout = Layout(Path(self.folder.name))
        self.rules = replace(RULES, group_window_s=0)

    def test_each_reason_is_told_once_across_runs(self) -> None:
        desk = RecordingChannel()
        settings = settings_with([desk], self.rules)
        for now in (NOON, NOON + 100, NOON + 200):
            service.notify(settings, self.layout, [matter()], now)
        self.assertEqual(len(desk.messages), 1)

    def test_the_message_reaches_the_channel_without_the_secret(self) -> None:
        desk = RecordingChannel()
        service.notify(
            settings_with([desk], self.rules),
            self.layout,
            [matter(summary="Rotate: password=hunter2 now")],
            NOON,
        )
        self.assertNotIn("hunter2", desk.messages[0].body)

    def test_the_next_channel_is_used_when_the_first_fails(self) -> None:
        down, up = RecordingChannel("a", fail=True), RecordingChannel("b")
        report = service.notify(settings_with([down, up], self.rules), self.layout, [matter()], NOON)
        self.assertEqual((report.sent, report.failed, len(up.messages)), (("approval:r-1",), (), 1))

    def test_when_every_channel_fails_it_is_retried_later_with_backoff(self) -> None:
        down = RecordingChannel(fail=True)
        settings = settings_with([down], self.rules)
        report = service.notify(settings, self.layout, [matter()], NOON)
        self.assertEqual((report.sent, len(report.failed)), ((), 1))
        self.assertEqual(service.notify(settings, self.layout, [matter()], NOON + 30).failed, ())
        down.fail = False
        again = service.notify(settings, self.layout, [matter()], NOON + 60)
        self.assertEqual(again.sent, ("approval:r-1",))
        self.assertEqual(store.load(self.layout).entries["approval:r-1"].attempts, 0)

    def test_a_crash_in_the_middle_keeps_what_was_already_sent(self) -> None:
        good = RecordingChannel("good")

        class Exploding:
            name = "boom"

            def send(self, message: Message) -> None:
                raise KeyboardInterrupt

        people = {"ana": person("ana", channels=("good",)), "bo": person("bo", channels=("boom",))}
        settings = Settings(self.rules, people, {"good": good, "boom": Exploding()}, 100)
        with self.assertRaises(KeyboardInterrupt):
            service.notify(settings, self.layout, [matter("a", owner="ana"), matter("b", owner="bo")], NOON)
        self.assertGreater(store.load(self.layout).entries["a"].sent_at, 0)
        self.assertEqual(store.load(self.layout).entries["b"].sent_at, 0)

    def test_escalation_goes_to_the_next_person_after_the_wait(self) -> None:
        desk = RecordingChannel()
        settings = settings_with([desk], self.rules)
        service.notify(settings, self.layout, [matter(urgent=True)], NOON)
        service.notify(settings, self.layout, [matter(urgent=True)], NOON + 7200)
        self.assertEqual([m.person for m in desk.messages], ["ana", "bo"])
        self.assertIn("first told ana", desk.messages[1].body)

    def test_dry_run_sends_and_saves_nothing(self) -> None:
        desk = RecordingChannel()
        report = service.notify(
            settings_with([desk], self.rules), self.layout, [matter()], NOON, dry_run=True
        )
        self.assertEqual(
            (report.sent, desk.messages, self.layout.state.exists()), (("approval:r-1",), [], False)
        )

    def test_too_many_matters_and_a_corrupt_ledger_are_refused(self) -> None:
        settings = replace(settings_with([RecordingChannel()], self.rules), max_reasons=2)
        with self.assertRaises(StateError):
            service.notify(settings, self.layout, [matter(str(n)) for n in range(3)], NOON)
        self.layout.state.write_text("[1, 2")
        with self.assertRaises(StateError):
            service.notify(settings_with([RecordingChannel()], self.rules), self.layout, [], NOON)
        self.layout.state.write_text('{"entries": {"a": {"reason": "b"}}}')
        with self.assertRaises(StateError):
            service.notify(settings_with([RecordingChannel()], self.rules), self.layout, [], NOON)

    def test_a_run_waits_while_another_process_holds_the_ledger(self) -> None:
        desk = RecordingChannel()
        finished = threading.Event()
        worker = threading.Thread(
            target=lambda: (
                service.notify(settings_with([desk], self.rules), self.layout, [matter()], NOON),
                finished.set(),
            )
        )
        with store.locked(self.layout):
            worker.start()
            self.assertFalse(finished.wait(0.4))
        self.assertTrue(finished.wait(5))
        worker.join()
        self.assertEqual(len(desk.messages), 1)

    def test_two_processes_at_once_send_one_message(self) -> None:
        sink = Path(self.folder.name, "sent.txt")
        home = Path(self.folder.name, "home")
        (home / "config").mkdir(parents=True)
        code = f"import sys; open({str(sink)!r}, 'a').write('x')"
        config = {
            "group_window_s": 0,
            "channels": {"desk": {"type": "command", "argv": [sys.executable, "-c", code]}},
            "people": {"ana": {"channels": ["desk"]}},
        }
        (home / "config" / "notices.yaml").write_text(json.dumps(config))
        waiting = Path(self.folder.name, "waiting.json")
        waiting.write_text(json.dumps([{"reason": "approval:r-1", "person": "ana", "summary": "Approve"}]))
        environ = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "ASTRONOUS_HOME": str(home)}
        command = [sys.executable, "-m", "astronous.observability.notices", "run", str(waiting)]
        processes = [subprocess.Popen(command, env=environ, stdout=subprocess.PIPE) for _ in range(6)]
        for process in processes:
            process.communicate()
            self.assertEqual(process.returncode, 0)
        self.assertEqual(sink.read_text(), "x")


class SettingsAndCommandTest(unittest.TestCase):
    def load(self, **overrides: Any) -> Settings:
        return load_settings({"ASTRONOUS_HOME": "/nonexistent"}, overrides)

    GOOD_CHANNELS = {
        "desk": {"type": "desktop"},
        "hook": {"type": "webhook", "url": "https://hooks.example.org/x", "secret_env": "HOOK"},
    }

    @unittest.skipUnless(sys.platform == "win32", "reason: Linux needs a desktop for notify-send")
    def test_windows_shows_a_message_without_another_program(self) -> None:
        message = Message("ana", "It's $(throw 'run') & done", "", urgent=False)
        patient = {"desk": {"type": "desktop", "timeout_s": 60}}
        self.load(channels=patient).channels["desk"].send(message)

    def test_a_complete_configuration_loads(self) -> None:
        people = {
            "ana": {
                "channels": ["desk", "hook"],
                "quiet": {"start": "22:00", "end": "07:00", "utc_offset_minutes": -180},
                "escalate_to": "bo",
            },
            "bo": {"channels": ["desk"]},
        }
        settings = self.load(channels=self.GOOD_CHANNELS, people=people, default_person="bo")
        self.assertEqual(settings.people["ana"].quiet, QuietHours(1320, 420, -180))
        self.assertEqual(settings.rules.default_person, "bo")

    def test_bad_configuration_is_refused(self) -> None:
        for bad in (
            {"nothing": 1},
            {"max_items": 0},
            {"channels": {"a": {"type": "pigeon"}}},
            {"channels": {"a": {"type": "command", "argv": "echo"}}},
            {"channels": {"a": {"type": "webhook", "url": "https://x.example.org"}}},
            {"channels": {"a": {"type": "webhook", "url": "http://x.example.org", "secret_env": "S"}}},
            {"channels": self.GOOD_CHANNELS, "people": {"ana": {"channels": ["missing"]}}},
            {
                "channels": self.GOOD_CHANNELS,
                "people": {"ana": {"channels": ["desk"], "escalate_to": "ghost"}},
            },
            {
                "channels": self.GOOD_CHANNELS,
                "people": {"ana": {"channels": ["desk"], "quiet": {"start": "25:00", "end": "07:00"}}},
            },
            {
                "channels": self.GOOD_CHANNELS,
                "people": {"ana": {"channels": ["desk"], "quiet": {"start": "07:00", "end": "07:00"}}},
            },
            {"channels": self.GOOD_CHANNELS, "people": {"ana": {"channels": ["desk"], "mood": 1}}},
            {
                "channels": self.GOOD_CHANNELS,
                "people": {"ana": {"channels": ["desk"]}},
                "default_person": "ghost",
            },
        ):
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                self.load(**bad)

    def test_matters_are_parsed_strictly(self) -> None:
        parsed = parse_matters('{"matters": [{"reason": "a", "person": "ana", "since": 5, "urgent": true}]}')
        self.assertEqual((parsed[0].urgent, parsed[0].since), (True, 5.0))
        for bad in (
            "nope",
            '"x"',
            '[{"person": "ana"}]',
            '[{"reason": "a", "person": "ana", "urgent": "yes"}]',
            "[3]",
        ):
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                parse_matters(bad)
        self.assertEqual(parse_matters(""), [])

    def run_cli(self, folder: str, *argv: str, stdin: str = "") -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = main(
                ["--state-dir", folder, *argv], {"ASTRONOUS_HOME": folder}, io.StringIO(stdin), lambda: NOON
            )
        return code, out.getvalue()

    def test_run_status_and_test_through_the_command_line(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "config").mkdir()
            Path(folder, "config", "notices.yaml").write_text(
                f"group_window_s: 0\nchannels:\n  desk: {{type: command, argv: ['{sys.executable}', '-c', 'import sys; sys.stdin.read()']}}\n"
                "people:\n  ana: {channels: [desk]}\n"
            )
            text = '[{"reason": "q:1", "person": "ana", "summary": "Answer"}]'
            code, output = self.run_cli(folder, "run", "--dry-run", "-", stdin=text)
            self.assertEqual((code, json.loads(output)["sent"]), (0, ["q:1"]))
            self.assertEqual(json.loads(self.run_cli(folder, "run", "-", stdin=text)[1])["sent"], ["q:1"])
            self.assertEqual(json.loads(self.run_cli(folder, "run", "-", stdin=text)[1])["sent"], [])
            self.assertEqual(len(json.loads(self.run_cli(folder, "status")[1])["entries"]), 1)
            self.assertEqual(json.loads(self.run_cli(folder, "test", "ana")[1])["sent"], ["test"])
            self.assertEqual(self.run_cli(folder, "test", "ghost")[0], 2)
            self.assertEqual(self.run_cli(folder, "run", "-", stdin="broken")[0], 2)

    def test_a_failing_channel_exits_three(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "config").mkdir()
            Path(folder, "config", "notices.yaml").write_text(
                "group_window_s: 0\nchannels:\n  desk: {type: command, argv: ['/nonexistent/x']}\npeople:\n  ana: {channels: [desk]}\n"
            )
            code, _ = self.run_cli(folder, "run", "-", stdin='[{"reason": "q:1", "person": "ana"}]')
            self.assertEqual(code, 3)


if __name__ == "__main__":
    unittest.main()
