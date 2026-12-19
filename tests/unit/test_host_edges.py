import contextlib
import hashlib
import hmac
import http.client
import io
import os
import random
import re
import shlex
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import yaml

from astronous.common.errors import ConfigError
from astronous.common.locks import try_lock
from astronous.delivery.host import Delivery, HostError, parse_settings
from astronous.delivery.host import cli as host_cli
from astronous.delivery.host.assemble import build_connector
from astronous.delivery.host.git import Remote
from astronous.delivery.host.inbound import interpret
from astronous.delivery.host.model import (
    Changes,
    Comment,
    Issue,
    Link,
    Proposal,
    ProposalStatus,
    delivery_from,
)
from astronous.delivery.host.secret import Secret, read_secret
from astronous.delivery.host.settings import SecretSource, Webhook
from astronous.delivery.host.state import State, StateFile
from astronous.delivery.host.webhook import Doorbell
from tests.unit.test_common_access import let_everyone_read
from tests.unit.test_host_world import START, TOKEN, GitHubCase, HostCase, git

DOCUMENTATION = Path(__file__).parents[2] / "docs/modules/host.md"
SOURCE = Path(__file__).parents[2] / "src"
WINDOWS = sys.platform == "win32"
HANGS = """
import subprocess, sys
child = (
    "import sys, time; from astronous.common.locks import lock; stream = open(sys.argv[1], 'a'); "
    "lock(stream); stream.write('locked'); stream.flush(); time.sleep(30)"
)
subprocess.run([sys.executable, "-c", child, sys.argv[1]])
"""
PLAIN = {"host": "git", "remote": "/srv/web-shop.git", "clone": "clone"}
GITHUB = {
    "host": "github",
    "repository": "example/web-shop",
    "clone": "clone",
    "token": {"environment": "CODE_TOKEN"},
}


class DecisionTest(unittest.TestCase):
    def test_order_of_facts_never_changes_the_result(self) -> None:
        settings = parse_settings("web-shop", {**PLAIN, "people": {"lead": "owner"}}, Path("/"))
        at = [f"2027-01-01T00:00:{second:02}Z" for second in range(4)]
        issues = [Issue(n, f"T{n}", "", "a", ("astronous",), n % 3 > 0, at[n % 4]) for n in range(1, 30)]
        comments = [Comment(f"comment-{n}", n, "/approve", "lead", True, at[n % 4]) for n in range(1, 30)]
        merged = [Proposal(f"b{n}", ProposalStatus.MERGED, n + 100, "a" * 40) for n in range(1, 30)]
        links = {f"r-{n}": Link(f"r-{n}", issue=n, followed=True, branch=f"b{n}") for n in range(1, 15)}
        expected = interpret(Changes({}, tuple(issues), tuple(comments), (), tuple(merged)), links, settings)
        self.assertGreater(len(expected.events), 40)
        shuffler = random.Random(7)
        for _ in range(50):
            for facts in (issues, comments, merged):
                shuffler.shuffle(facts)  # type: ignore[arg-type]
            mixed = dict(shuffler.sample(sorted(links.items()), len(links)))
            changes = Changes({}, tuple(issues), tuple(comments), (), tuple(merged))
            self.assertEqual(interpret(changes, mixed, settings), expected)


class SettingsTest(unittest.TestCase):
    def test_each_wrong_value_names_its_key(self) -> None:
        cases: list[tuple[str, dict[str, Any]]] = [
            ("sennd: unknown key", {"sennd": True}),
            ("host: must be", {"host": "other"}),
            ("send: must be true or false", {"send": "yes"}),
            ("repository: must be owner/name", {"repository": "web-shop"}),
            ("repository: must be owner/name", {"repository": "../.."}),
            ("token: must be {file", {"token": "abc"}),
            ("remote: must not contain a user", {"remote": "https://user:abc" + "@code.example/a.git"}),
            ("remote: must be a path", {"remote": "--upload-pack=touch x"}),
            ("remote: must be a path", {"remote": "ext::sh -c id"}),
            ("api: must start with https", {"api": "http://code.example"}),
            ("branch_prefix", {"branch_prefix": ""}),
            ("base", {"base": "--all"}),
            ("people: must map", {"people": ["lead"]}),
            ("requesters: must be a list", {"requesters": "lead"}),
            ("poll: must be", {"poll": 60}),
            ("poll: must be at least", {"poll": "0s"}),
            ("writes_per_cycle", {"writes_per_cycle": 0}),
            ("label", {"label": "a,b"}),
            ("webhook.listen", {"webhook": {"listen": "0.0.0.0:80", "secret": {"environment": "X"}}}),
            ("clone: is required", {"clone": None}),
        ]
        for expected, change in cases:
            with self.subTest(change=change), self.assertRaises(ConfigError) as caught:
                parse_settings("web-shop", {**GITHUB, **change}, Path("/"))
            self.assertIn(f"projects.web-shop.{expected}", str(caught.exception))

    def test_every_problem_is_reported_at_once(self) -> None:
        with self.assertRaises(ConfigError) as caught:
            parse_settings("web-shop", {**GITHUB, "send": 1, "poll": 1, "token": 1}, Path("/"))
        self.assertEqual(len(str(caught.exception).splitlines()), 3)

    def test_secret_must_be_private_and_never_shows_itself(self) -> None:
        with contextlib.ExitStack() as stack:
            folder = Path(stack.enter_context(tempfile.TemporaryDirectory()))
            path = folder / "token"
            path.write_text(f"{TOKEN}\n", encoding="utf-8")
            let_everyone_read(path)
            with self.assertRaisesRegex(ConfigError, "run: (chmod 600|icacls) ") as refused:
                read_secret(SecretSource(file=path), {})
            remedy = str(refused.exception).split("run: ")[1]
            subprocess.run(remedy if WINDOWS else shlex.split(remedy), check=True, capture_output=True)
            secret = read_secret(SecretSource(file=path), {})
            self.assertEqual(secret.reveal(), TOKEN)
            self.assertNotIn(TOKEN, f"{secret} {secret!r}")
        with self.assertRaisesRegex(ConfigError, "the variable CODE_TOKEN"):
            read_secret(SecretSource(environment="CODE_TOKEN"), {"CODE_TOKEN": "two words"})

    def test_git_receives_the_token_only_for_the_host_it_belongs_to(self) -> None:
        for remote, logs_in in (
            ("", True),
            ("https://github.com.evil.example/a/b.git", False),
            ("http://github.com/a/b.git", False),
            ("ssh://github.com/a/b.git", False),
        ):
            settings = parse_settings("web-shop", {**GITHUB, "remote": remote}, Path("/"))
            connector = build_connector(
                settings, mock.Mock(), Path("/none"), {"CODE_TOKEN": TOKEN}, lambda: START
            )
            environment = connector.host._remote.environment  # type: ignore[attr-defined]
            self.assertEqual(bool(environment), logs_in, remote)
            self.assertNotIn(TOKEN, repr(connector.host._remote))  # type: ignore[attr-defined]

    def test_wrong_deliveries_are_refused(self) -> None:
        good = {"request": "r-1", "title": "T"}
        for change in (
            {"request": "../x"},
            {"request": "a..b"},
            {"request": "a.lock"},
            {"commit": "--force"},
            {"commit": "abc1234"},
            {"title": " "},
            {"title": 4},
            {"result": "great"},
            {"evidence": [{"name": "x"}]},
            {"evidence": 5},
            {"other": 1},
        ):
            with self.subTest(change=change), self.assertRaises(HostError):
                delivery_from({**good, **change})
        self.assertEqual(delivery_from(good), Delivery("r-1", "T"))


class GitTest(HostCase):
    def test_a_branch_that_moves_before_the_push_is_not_overwritten(self) -> None:
        remote = Remote(self.clone, str(self.remote))
        commit = self.commit("mine")
        with mock.patch.object(Remote, "tips", return_value={}):
            git(self.clone, "push", "--quiet", str(self.remote), "HEAD~1:refs/heads/work")
            with self.assertRaisesRegex(HostError, "was refused"):
                remote.push_commit("work", commit, ())
        self.assertNotEqual(self.tips()["refs/heads/work"], commit)

    def test_a_command_that_hangs_is_stopped_with_its_children(self) -> None:
        program, alive = self.root / "ssh.py", self.root / "alive"
        program.write_text(HANGS, encoding="utf-8")
        ssh = " ".join(f'"{Path(part).as_posix()}"' for part in (sys.executable, program, alive))
        variables = {"GIT_SSH_COMMAND": ssh, "GIT_SSH_VARIANT": "simple", "PYTHONPATH": str(SOURCE)}
        remote = Remote(self.clone, "ssh://code.example/web-shop.git", variables)
        with (
            mock.patch("astronous.delivery.host.git.SECONDS_PER_COMMAND", 2.0),
            self.assertRaisesRegex(HostError, "took more than"),
        ):
            remote.tips("main")
        self.assertEqual(alive.read_text(encoding="utf-8"), "locked")
        self.assertTrue(_freed(alive), "the child of the child still runs")


def _freed(path: Path) -> bool:
    """Say whether the holder of the lock ends within a few seconds."""
    with path.open("a") as stream:
        for _ in range(500):
            try:
                try_lock(stream)
                return True
            except BlockingIOError:
                time.sleep(0.01)
    return False


class WebhookTest(unittest.TestCase):
    def setUp(self) -> None:
        self.rings: list[None] = []
        settings = Webhook("127.0.0.1", 0, SecretSource())
        self.bell = Doorbell(settings, Secret("shared"), lambda: self.rings.append(None))
        self.bell.__enter__()
        self.addCleanup(self.bell.__exit__)

    def call(self, body: bytes, signature: str | None) -> int:
        connection = http.client.HTTPConnection("127.0.0.1", self.bell.port, timeout=10)
        headers = {} if signature is None else {"X-Hub-Signature-256": signature}
        connection.request("POST", "/", body, headers)
        status = connection.getresponse().status
        connection.close()
        return status

    def test_only_a_signed_call_rings(self) -> None:
        body = b'{"action": "approved"}'
        good = "sha256=" + hmac.new(b"shared", body, hashlib.sha256).hexdigest()
        self.assertEqual(self.call(body, good), 204)
        self.assertEqual(len(self.rings), 1)
        for wrong in (None, "", "sha256=", good[:-1] + "x", "sha256=\xe9"):
            self.assertEqual(self.call(body, wrong), 401)
        self.assertEqual(self.call(body + b" ", good), 401)
        self.assertEqual(len(self.rings), 1)

    def test_oversized_and_unfinished_calls_are_dropped(self) -> None:
        with mock.patch("astronous.delivery.host.webhook.SECONDS_PER_CALL", 0.2):
            for head, expected in (
                (b"POST / HTTP/1.0\r\nContent-Length: 99999999\r\n\r\n", b"413"),
                (b"POST / HTTP/1.0\r\nContent-Length: -1\r\n\r\n", b"411"),
                (b"POST / HTTP/1.0\r\n\r\n", b"411"),
            ):
                with socket.create_connection(("127.0.0.1", self.bell.port), timeout=5) as caller:
                    caller.sendall(head)
                    self.assertIn(expected, caller.recv(100))
        self.assertEqual(self.rings, [])


class CommandTest(GitHubCase):
    def setUp(self) -> None:
        super().setUp()
        self.home = self.root / "home"
        (self.home / "config").mkdir(parents=True)

    def configure(self, **changes: Any) -> None:
        document = {"projects": {"web-shop": self.entry(**changes)}}
        (self.home / "config/host.yaml").write_text(yaml.safe_dump(document), encoding="utf-8")

    def run_command(self, *arguments: str) -> tuple[int, str]:
        output = io.StringIO()
        environment = {"ASTRONOUS_HOME": str(self.home), "CODE_TOKEN": TOKEN}
        with (
            mock.patch.dict(os.environ, environment),
            contextlib.redirect_stdout(output),
            contextlib.redirect_stderr(output),
        ):
            code = host_cli.main(arguments)
        return code, output.getvalue()

    def test_mistakes_give_one_line_and_no_traceback(self) -> None:
        self.assertEqual(self.run_command("sync", "web-shop")[0], 1)
        self.configure()
        for arguments in (("sync", "other"), ("deliver", "web-shop", "r-1"), ("deliver", "web-shop", "../x")):
            code, output = self.run_command(*arguments)
            self.assertEqual((code, output[:6]), (1, "error:"), output)

    def test_text_of_the_host_cannot_control_the_terminal(self) -> None:
        self.configure()
        self.world.add_issue("\x1b]0;owned\x07 title\r\nfake line")
        self.run_command("sync", "web-shop")
        _, output = self.run_command("events", "web-shop")
        self.assertEqual(len(output.splitlines()), 1)
        self.assertNotRegex(output, r"[\x00-\x09\x0b-\x1f]")

    def test_watch_reads_at_once_when_the_bell_rings_and_stops_on_request(self) -> None:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        webhook = {"listen": f"127.0.0.1:{port}", "secret": {"environment": "HOOK"}}
        self.configure(poll="1h", webhook=webhook)
        environment = {**os.environ, "ASTRONOUS_HOME": str(self.home), "CODE_TOKEN": TOKEN, "HOOK": "shared"}
        command = [sys.executable, "-c", WATCH, "watch", "web-shop"]
        # A request to stop reaches only a process group of its own on Windows, and is named differently.
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        process = subprocess.Popen(
            command, env=environment, stdout=subprocess.PIPE, encoding="utf-8", creationflags=flags
        )
        guard = threading.Timer(30, process.kill)
        guard.start()
        self.addCleanup(guard.cancel)
        assert process.stdout
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        self.assertIn("0 new event(s)", process.stdout.readline())
        self.world.add_issue()
        signature = "sha256=" + hmac.new(b"shared", b"{}", hashlib.sha256).hexdigest()
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        connection.request("POST", "/", b"{}", {"X-Hub-Signature-256": signature})
        self.assertEqual(connection.getresponse().status, 204)
        connection.close()
        self.assertIn("1 new event(s)", process.stdout.readline())
        process.send_signal(getattr(signal, "CTRL_BREAK_EVENT", signal.SIGTERM))
        self.assertEqual(process.wait(10), 0)

    def test_guide_works_as_written(self) -> None:
        guide = DOCUMENTATION.read_text(encoding="utf-8").split("## In five minutes")[1].split("\n## ")[0]
        blocks = re.findall(r"```sh\n(.*?)```", guide, re.DOTALL)
        self.assertGreaterEqual(len(blocks), 3)
        work = self.root / "guide"
        work.mkdir()
        environment = {**os.environ, "HOME": str(work), "ASTRONOUS_HOME": str(work / "factory")}
        environment |= {"PYTHONPATH": str(SOURCE), "GIT_CONFIG_GLOBAL": os.devnull}
        interpreter = f"""python3() {{ '{Path(sys.executable).as_posix()}' "$@"; }}"""
        done = subprocess.run(
            [_bash(), "-euo", "pipefail", "-c", "\n".join((interpreter, *blocks))],
            cwd=work,
            env=environment,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        for expected in ("would send: push r-1", "sent: push r-1", "Adds the cart", "merged     r-1"):
            self.assertIn(expected, done.stdout)


def _bash() -> str:
    if not WINDOWS:
        return "bash"
    # Windows finds its own `bash.exe` first, which starts Linux; the one that comes with Git is wanted.
    command = ["git", "--exec-path"]
    found = subprocess.run(command, capture_output=True, encoding="utf-8", check=True).stdout.strip()
    return str(Path(found).parents[2] / "bin/bash.exe")


WATCH = """
import sys
import tempfile
from astronous.delivery.host import cli
cli.SHORTEST_PAUSE = 0.1
sys.exit(cli.main(sys.argv[1:]))
"""


class LoadTest(GitHubCase):
    def test_ten_thousand_followed_requests_cost_two_calls_when_nothing_changed(self) -> None:
        commit = self.commit("shared")
        connector = self.connect()
        links = {
            f"r-{n}": Link(f"r-{n}", n, True, "x", n + 20_000, f"astronous-pr/r-{n}", "open", (commit,))
            for n in range(1, 10_001)
        }
        StateFile(self.root / "state/state.json").save(State(links=links))
        for _ in range(3):
            connector.cycle()
        self.world.calls.clear()
        started = time.process_time()
        report = connector.cycle()
        self.assertEqual((report.problems, len(self.world.calls)), ([], 2))
        self.assertLess(time.process_time() - started, 5)


if __name__ == "__main__":
    unittest.main()
