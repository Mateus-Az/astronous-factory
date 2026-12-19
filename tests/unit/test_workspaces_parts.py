"""The parts of the pool on their own: choosing what to remove, copying, commands, configuration and the guide."""

import contextlib
import io
import os
import random
import re
import shlex
import sys
import tempfile
import time
import unittest
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from dataclasses import replace
from itertools import pairwise
from multiprocessing import get_context
from pathlib import Path
from typing import Any
from unittest import mock

from astronous.common.errors import ConfigError
from astronous.common.trees import remove_tree
from astronous.execution.workspaces import (
    CacheAccess,
    Command,
    Limits,
    Pool,
    Ports,
    PrepareError,
    Project,
    Request,
    Settings,
    Start,
    parse_settings,
    run_command,
)
from astronous.execution.workspaces.cli import main
from astronous.execution.workspaces.cloning import can_share, copy_tree, find_mentions
from astronous.execution.workspaces.model import Copy, State
from astronous.execution.workspaces.room import Unused, Use, choose_removals
from tests.unit.workspaces_world import INSTALL, UNLIMITED, PoolCase, python

GUIDE = Path(__file__).parents[2] / "docs/modules/workspaces.md"
READ_ONLY_PROGRAM = 0o444 if sys.platform == "win32" else 0o555
"""The mode of a file after `chmod(0o555)`: Windows tells a program by its name, not by a permission."""


def work_in_another_process(root: str, repository: str, commit: str, name: str) -> list[str]:
    pool = Pool(Path(root), Settings(UNLIMITED, 100, 60, {}), Ports(run_command, flush=lambda: None))
    project = Project(
        "web-shop",
        Path(repository),
        prepare=((sys.executable, "-c", INSTALL),),
        key_files=("deps.lock",),
        ready=3,
    )
    found = []
    for number in range(4):
        pool.warm(project, commit)
        pool.recover()
        workspace = pool.lease(Request(project, commit, f"{name}-{number}"))
        assert (workspace.path / "installed/library").read_text() == "v1"
        found.append(workspace.id)
        if number % 2:
            pool.release(f"{name}-{number}")
    return found


class ManyAtOnce(PoolCase):
    def test_processes_share_a_pool_without_sharing_a_copy(self) -> None:
        arguments = (str(self.home / "pool"), str(self.repository), self.base)
        with ProcessPoolExecutor(4, mp_context=get_context("spawn")) as processes:
            running = [
                processes.submit(work_in_another_process, *arguments, f"p{number}") for number in range(4)
            ]
            ids = [found for item in running for found in item.result()]
        self.assertEqual(len(set(ids)), 16)
        self.assertEqual(sum(copy.state is State.LEASED for copy in self.pool.store.copies()), 8)
        self.assertEqual(len(self.pool.store.templates()), 1)
        self.assertEqual(list((self.home / "pool/building").iterdir()), [])

    def test_lease_stays_fast_with_a_thousand_copies_in_use(self) -> None:
        self.pool.warm(replace(self.project, ready=24), self.base)
        with self.pool.store.lock():
            for number in range(1000):
                _, claim = self.pool.store.add(Copy("", "web-shop", State.LEASED, holder=f"busy-{number}"))
                claim.end()
        began = time.monotonic()
        with ThreadPoolExecutor(8) as threads:
            found = list(threads.map(lambda n: self.pool.lease(self.ask(f"job-{n}")), range(24)))
        self.assertLess(time.monotonic() - began, 20)
        self.assertEqual({item.start for item in found}, {Start.READY})
        self.assertEqual(len({item.id for item in found}), 24)


class ChoosingRemovals(unittest.TestCase):
    limits = Limits(copies=4, disk=100, keep_free=10, cache=0)

    def choose(self, use: Use, needed: Use, unused: list[Unused]) -> list[str] | None:
        chosen = choose_removals(use, needed, self.limits, unused)
        return None if chosen is None else [item.id for item in chosen]

    def test_oldest_goes_first_whatever_the_order_of_the_facts(self) -> None:
        unused = [Unused(str(age), 20, age, is_template=age % 2 == 0) for age in range(5)]
        for seed in range(20):
            random.Random(seed).shuffle(unused)
            self.assertEqual(self.choose(Use(3, 100, 50), Use(1, 30, 0), unused), ["0", "1"])

    def test_nothing_goes_when_everything_fits(self) -> None:
        self.assertEqual(self.choose(Use(3, 50, 50), Use(1, 30, 0), [Unused("a", 1, 1, False)]), [])

    def test_only_what_helps_is_removed(self) -> None:
        unused = [
            Unused("template", 50, 1, True),
            Unused("shared", 0, 2, False),
            Unused("real", 30, 3, False),
        ]
        self.assertEqual(self.choose(Use(4, 50, 50), Use(1, 0, 0), unused), ["shared"])
        self.assertEqual(self.choose(Use(1, 90, 50), Use(1, 30, 0), unused[1:]), ["real"])

    def test_no_answer_when_removing_everything_is_not_enough(self) -> None:
        self.assertIsNone(self.choose(Use(1, 0, 5), Use(1, 0, 0), [Unused("a", 1, 1, False)]))


class CopyingTrees(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.source = self.home / "source"
        self.source.mkdir()

    def test_copy_is_independent_and_keeps_modes_and_links(self) -> None:
        (self.source / "one").write_text("text")
        os.link(self.source / "one", self.source / "two")
        (self.source / "link").symlink_to("one")
        (self.source / "one").chmod(0o555)
        for shares in {False, can_share(self.home)}:
            target = self.home / f"target-{shares}"
            written = copy_tree(self.source, target, shares=shares)
            self.assertEqual(written, 0 if shares else 8)
            self.assertEqual(
                ((target / "one").stat().st_mode & 0o777, (target / "link").readlink()),
                (READ_ONLY_PROGRAM, Path("one")),
            )
            (target / "two").chmod(0o644)
            (target / "two").write_text("changed")
            self.assertEqual((self.source / "one").read_text(), "text")

    @unittest.skipIf(sys.platform == "win32", "reason: only Linux has the request that shares content")
    def test_refused_sharing_falls_back_to_a_real_copy(self) -> None:
        (self.source / "one").write_text("text")
        with mock.patch("fcntl.ioctl", side_effect=OSError):
            self.assertFalse(can_share(self.home))
            self.assertEqual(copy_tree(self.source, self.home / "target", shares=True), 4)
        self.assertEqual((self.home / "target/one").read_text(), "text")

    @unittest.skipUnless(sys.platform == "win32", "reason: other systems may share the content")
    def test_windows_makes_a_real_copy_even_when_asked_to_share(self) -> None:
        (self.source / "one").write_text("text")
        self.assertFalse(can_share(self.home))
        self.assertEqual(copy_tree(self.source, self.home / "target", shares=True), 4)
        self.assertEqual((self.home / "target/one").read_text(), "text")

    def test_mentions_are_found_across_blocks_and_binaries_are_counted(self) -> None:
        (self.source / "long").write_bytes(b"a" * ((1 << 20) - 3) + b"/old/place")
        (self.source / "binary").write_bytes(b"\0/old/place")
        (self.source / "other").write_text("/new/place")
        self.assertEqual(find_mentions(self.source, "/old/place"), (["long"], 1))

    def test_removal_never_follows_a_link(self) -> None:
        (self.source / "precious").touch()
        (self.home / "link").symlink_to(self.source)
        self.assertTrue(remove_tree(self.home / "link"))
        self.assertTrue((self.source / "precious").exists())


class RunningCommands(unittest.TestCase):
    sleeper = "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])"

    def run_script(self, script: str, timeout_s: float = 10) -> tuple[int, str]:
        # Python does not start on Windows without the second one.
        environment = {name: os.environ[name] for name in ("PATH", "SYSTEMROOT") if name in os.environ}
        arguments = python(f"import subprocess, sys, time; {script}")
        ended = run_command(Command(arguments, Path("/"), environment, timeout_s, trusted=True))
        return ended.exit_code, ended.output

    def test_only_the_end_of_a_long_output_is_kept(self) -> None:
        code, output = self.run_script("print('x' * 5000000); print('the end'); sys.exit(3)")
        self.assertEqual((code, output[-7:]), (3, "the end"))
        self.assertLessEqual(len(output), 16_000)

    def test_slow_command_is_stopped_with_its_children(self) -> None:
        began = time.monotonic()
        with self.assertRaisesRegex(PrepareError, "took longer than 2 s: started"):
            self.run_script(f"print('started', flush=True); {self.sleeper}; time.sleep(30)", 2)
        self.assertLess(time.monotonic() - began, 5)

    def test_background_child_does_not_hold_the_command(self) -> None:
        began = time.monotonic()
        self.assertEqual(self.run_script(f"{self.sleeper}; print('done')"), (0, "done"))
        self.assertLess(time.monotonic() - began, 5)

    def test_child_that_left_the_group_does_not_hold_the_command(self) -> None:
        child = (
            "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(8)'], start_new_session=True)"
        )
        began = time.monotonic()
        self.assertEqual(self.run_script(f"{child}; print('done')"), (0, "done"))
        self.assertLess(time.monotonic() - began, 5)

    def test_missing_program_is_named(self) -> None:
        with self.assertRaisesRegex(PrepareError, "no-such-tool cannot start"):
            run_command(Command(("no-such-tool",), Path("/"), {}, 1, trusted=True))


class Configuration(unittest.TestCase):
    project: dict[str, Any] = {
        "repository": str(Path("/srv/web-shop").absolute()),
        "prepare": [["npm", "ci"]],
        "key_files": ["package-lock.json"],
    }

    def test_project_inherits_shared_values_then_shipped_ones(self) -> None:
        shared = {"ready": 7, "caches": {"npm_config_cache": "read_only"}}
        settings = parse_settings({"defaults": shared, "projects": {"web-shop": self.project}})
        project = settings.projects["web-shop"]
        self.assertEqual((project.ready, project.timeout_s, project.base), (7, 1200, "origin/main"))
        self.assertEqual(project.caches, {"npm_config_cache": CacheAccess.READ_ONLY})
        self.assertEqual(settings.lease_s, 86400)

    def test_every_mistake_names_its_place(self) -> None:
        def project(**changes: Any) -> dict[str, Any]:
            return {"projects": {"web-shop": {**self.project, **changes}}}

        cases: list[tuple[Any, str]] = [
            ([], "the file: must be a mapping"),
            ({"limit": {}}, "unknown key limit; known: defaults"),
            ({"limits": {"copies": -1}}, "limits.copies: must be a whole number"),
            ({"limits": {"disk": 5}}, "limits.disk: must be a size"),
            ({"lease": "soon"}, "lease: must be a duration"),
            ({"projects": {"../up": self.project}}, "a name has letters"),
            ({"defaults": {"repository": "/x"}}, "defaults: unknown key repository"),
            (project(repository="web-shop"), "repository: must be the full path"),
            (project(prepare="npm ci"), "prepare: must be a list of commands"),
            (project(prepare=[["npm", 5]]), "prepare: must be a text"),
            (project(key_files=[]), "key_files: name the files that decide"),
            (project(ready=True), "ready: must be a whole number"),
            (project(caches={"A": "shared"}), "caches.A: must be read_only or private"),
            (project(environment={"A B": "x"}), "'A B' is not the name of an environment variable"),
            (project(environment={"A": 1}), "environment.A: must be a text"),
        ]
        for values, message in cases:
            with self.subTest(message), self.assertRaisesRegex(ConfigError, re.escape(message)):
                parse_settings(values)


class CommandLine(PoolCase):
    def call(self, *arguments: str) -> tuple[int, str, str]:
        output, errors = io.StringIO(), io.StringIO()
        with (
            contextlib.redirect_stdout(output),
            contextlib.redirect_stderr(errors),
            mock.patch.dict(os.environ, {"ASTRONOUS_HOME": str(self.home / "factory")}),
            mock.patch("os.sync", create=True),
        ):
            code = main(arguments)
        return code, output.getvalue(), errors.getvalue()

    def test_the_guide_works_as_written(self) -> None:
        text = GUIDE.read_text(encoding="utf-8").replace("/srv/web-shop", str(self.repository))
        configuration = re.search(r"```yaml\n(.*?)```", text, re.DOTALL)
        session = re.search(r"```console\n(.*?)```", text, re.DOTALL)
        assert configuration and session
        (self.home / "factory/config").mkdir(parents=True)
        (self.home / "factory/config/workspaces.yaml").write_text(configuration[1])
        steps = [(index, line) for index, line in enumerate(session[1].splitlines()) if line.startswith("$ ")]
        lines = session[1].splitlines()
        self.assertGreaterEqual(len(steps), 6)
        for (start, line), (end, _) in pairwise([*steps, (len(lines), "")]):
            with self.subTest(line):
                arguments = shlex.split(line.removeprefix("$ python -m astronous.execution.workspaces "))
                code, output, errors = self.call(*arguments)
                self.assertEqual((code, errors), (0, ""))
                self.assertEqual(self.shape(output), self.shape("\n".join(lines[start + 1 : end])))

    def shape(self, text: str) -> list[str]:
        """Replace what differs on every run: identifiers, places and measurements."""
        text = text.replace("\\", "/")
        text = re.sub(r"\S*/workspaces/copies/\w+/web-shop-\w+", "COPY", text)
        text = re.sub(r"copies share it|each copy takes as much again", "SHARING", text)
        text = re.sub(r"template [0-9a-f]{12}", "template KEY", text)
        return re.sub(r"[\d.]+ (?:(s)|[KMG]?B)\b", r"NUMBER \1", text).strip().splitlines()

    def test_kept_work_and_mistakes_have_their_own_exit_codes(self) -> None:
        (self.home / "factory/config").mkdir(parents=True)
        file = self.home / "factory/config/workspaces.yaml"
        self.assertEqual(self.call("lease", "web-shop", "--holder", "a")[0], 2)
        file.write_text(
            f"limits: {{keep_free: 0KB}}\nprojects:\n  web-shop: {{repository: {self.repository}, base: main, ready: 1}}\n"
        )
        code, tree, _ = self.call("lease", "web-shop", "--holder", "a")
        self.assertEqual(code, 0)
        Path(tree.strip(), "new.txt").write_text("work")
        code, output, _ = self.call("release", "a")
        self.assertEqual((code, "never committed" in output), (3, True))
        self.assertIn("never committed", self.call("status")[1])
        self.assertEqual(self.call("release", "a")[0], 1)
        self.assertEqual(self.call("lease", "web-shop", "--holder", "b", "--commit=--all")[0], 1)
        file.write_text("projects: [")
        self.assertEqual(self.call("status")[0], 2)


if __name__ == "__main__":
    unittest.main()
