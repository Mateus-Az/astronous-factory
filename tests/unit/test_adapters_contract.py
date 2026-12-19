"""Every adapter passes the same contract: agents fed in three ways, and the built-in command."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from astronous.adapters import (
    Adapter,
    AgentAdapter,
    Assignment,
    Cause,
    CommandAdapter,
    Handle,
    Observation,
    Step,
    parse_definition,
)
from astronous.adapters.process import GroupProcess, Launch, attach, launch
from astronous.common.errors import AdapterError
from astronous.common.processes import kill_pid, start_time

_SUCCEED = "print('working', flush=True)"
_PROSE = "import sys; print('we should handle the case: usage limit reached', file=sys.stderr); raise SystemExit(1)"


def wait_until(condition, seconds: float = 10.0) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("the condition did not become true in time")
        time.sleep(0.01)


def is_gone(pid: int) -> bool:
    return not start_time(pid)


class AdapterContract:
    """Mixed into one test case per adapter. `script` is the body of a Python program."""

    environ = {**os.environ, "FACTORY_SECRET": "never-shown"}

    def adapter(self) -> Adapter:
        raise NotImplementedError

    def assignment(self, script: str) -> Assignment:
        raise NotImplementedError

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.folder = self.root / "job"
        self.folder.mkdir()
        self.work = self.root / "tree"
        self.work.mkdir()

    def program(self, script: str) -> str:
        path = self.root / "program.py"
        path.write_text(f"{script}\n", encoding="utf-8")
        return str(path)

    def start(self, script: str) -> tuple[Adapter, Handle]:
        adapter = self.adapter()
        handle = adapter.start(self.assignment(script), self.folder)
        self.addCleanup(handle.process.stop, 0)
        return adapter, handle

    def run_to_end(self, script: str) -> Observation:
        adapter, handle = self.start(script)
        self.assertTrue(handle.process.wait(10))
        return adapter.observe(handle)

    def test_success_is_ok(self) -> None:
        seen = self.run_to_end(self.succeed)
        self.assertEqual((seen.running, seen.cause, seen.exit_code), (False, Cause.OK, 0))
        self.assertGreater(seen.activity, 0)

    def test_failure_is_not_ok_and_not_a_pause(self) -> None:
        seen = self.run_to_end(_PROSE)
        self.assertIn(seen.cause, (Cause.EXIT, Cause.CRASH))
        self.assertIsNone(seen.pause)

    def test_killed_work_is_a_crash(self) -> None:
        adapter, handle = self.start("import time; print('begun', flush=True); time.sleep(30)")
        kill_pid(self.leader(handle))
        self.assertTrue(handle.process.wait(5))
        seen = adapter.observe(handle)
        self.assertEqual((seen.cause, seen.exit_code, seen.was_killed), (Cause.CRASH, None, True))

    def test_stop_ends_the_whole_group_even_what_ignores_the_request(self) -> None:
        child_code = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(30)"
        script = (
            "import subprocess, sys, time\n"
            "from pathlib import Path\n"
            f"child = subprocess.Popen([sys.executable, '-c', {child_code!r}])\n"
            "Path('child').write_text(str(child.pid), encoding='ascii')\n"
            "time.sleep(30)\n"
        )
        adapter, handle = self.start(script)
        wait_until(lambda: (self.work / "child").exists() and (self.work / "child").read_text().strip())
        child = int((self.work / "child").read_text())
        self.assertTrue(adapter.observe(handle).running)
        adapter.stop(handle)
        self.assertFalse(adapter.observe(handle).running)
        wait_until(lambda: is_gone(child), 2)
        adapter.stop(handle)

    def test_children_left_behind_end_with_the_work(self) -> None:
        script = (
            "import subprocess, sys\n"
            "from pathlib import Path\n"
            "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
            "Path('child').write_text(str(child.pid), encoding='ascii')\n"
            f"{self.succeed}\n"
        )
        seen = self.run_to_end(script)
        self.assertIs(seen.cause, Cause.OK)
        wait_until(lambda: is_gone(int((self.work / "child").read_text())), 2)

    def test_work_is_never_started_twice(self) -> None:
        script = (
            "from pathlib import Path\n"
            "with Path('count').open('a', encoding='utf-8') as f: f.write('once\\n')\n"
            f"{self.succeed}\n"
        )
        self.run_to_end(script)
        with self.assertRaisesRegex(AdapterError, "launched before"):
            self.adapter().start(self.assignment(self.succeed), self.folder)
        self.assertEqual((self.work / "count").read_text(), "once\n")

    def test_another_worker_attaches_and_reads_the_real_exit_code(self) -> None:
        script = (
            "import time\n"
            "from pathlib import Path\n"
            "while not Path('go').exists(): time.sleep(0.01)\n"
            f"{self.succeed}\n"
        )
        self.start(script)
        adapter = self.adapter()
        found = adapter.attach(self.folder)
        assert found is not None
        self.assertTrue(adapter.observe(found).running)
        (self.work / "go").touch()
        self.assertTrue(found.process.wait(5))
        self.assertIs(adapter.observe(found).cause, Cause.OK)
        later = self.adapter().attach(self.folder)
        assert later is not None
        self.assertEqual(adapter.observe(later).exit_code, 0)

    def test_a_reused_process_number_is_not_adopted(self) -> None:
        _, handle = self.start("import time; time.sleep(30)")
        identity = handle.process.folder / "identity"
        original = identity.read_text()
        first, boot = original.strip().rsplit("\n", 1)
        if ")" in first:
            name, _, fields = first.rpartition(")")
            values = fields.split()
            values[19] = str(int(values[19]) - 1)
            changed = f"{name}) {' '.join(values)}\n{boot}\n"
        else:
            pid_text, started = first.split(" ", 1)
            changed = f"{pid_text} {int(started) - 1}\n{boot}\n"
        identity.write_text(changed)
        other = self.adapter().attach(self.folder)
        assert other is not None
        self.assertFalse(other.process.is_running)
        other.process.stop(0)
        identity.write_text(original)
        self.assertTrue(handle.process.is_running)

    def test_work_that_never_began_can_no_longer_begin(self) -> None:
        self.assertIsNone(self.adapter().attach(self.folder))
        (self.folder / "process").mkdir()
        self.assertIsNone(self.adapter().attach(self.folder))
        self.assertTrue((self.folder / "process" / "begun").is_dir())

    def test_only_listed_variables_reach_the_work(self) -> None:
        script = (
            "import os\n"
            "from pathlib import Path\n"
            "Path('seen').write_text('\\n'.join(f'{k}={v}' for k, v in os.environ.items()), encoding='utf-8')\n"
            f"{self.succeed}\n"
        )
        self.run_to_end(script)
        seen = (self.work / "seen").read_text()
        self.assertNotIn("never-shown", seen)
        self.assertIn("ASTRONOUS_OUTPUT=/out", seen)

    def test_the_machine_prefix_receives_the_memory_limit(self) -> None:
        limiter = self.root / "limiter.py"
        limiter.write_text(
            "import subprocess, sys\n"
            "from pathlib import Path\n"
            "Path('limit').write_text(sys.argv[1] + '\\n', encoding='utf-8')\n"
            "raise SystemExit(subprocess.call(sys.argv[2:]))\n",
            encoding="utf-8",
        )
        self.wrap = (sys.executable, str(limiter), "max={memory}")
        self.assertIs(self.run_to_end(self.succeed).cause, Cause.OK)
        self.assertEqual((self.work / "limit").read_text(), "max=1024\n")

    succeed = _SUCCEED
    wrap: tuple[str, ...] = ()

    def leader(self, handle: Handle) -> int:
        return int((handle.process.folder / "identity").read_text().split(" ", 1)[0])

    def common(self) -> dict[str, object]:
        return {
            "directory": self.work,
            "memory": 1024,
            "wrap": self.wrap,
            "environment": {"ASTRONOUS_OUTPUT": "/out"},
        }


class AgentContract(AdapterContract):
    feed = ""
    declared: dict[str, object] = {}

    def declaration(self) -> dict[str, object]:
        return {
            "start": [sys.executable, str(self.root / "program.py"), "{model}"],
            "input": self.feed,
            **self.declared,
        }

    def adapter(self) -> Adapter:
        return AgentAdapter(parse_definition("agent", self.declaration()), self.environ)

    def assignment(self, script: str) -> Assignment:
        self.program(script)
        return Assignment(input="-x; $(touch hacked)\n../y", model="model-a", **self.common())

    def test_a_declared_limit_pauses_the_account(self) -> None:
        seen = self.run_to_end(self.limit)
        assert seen.pause is not None
        self.assertIs(seen.cause, Cause.QUOTA)
        self.assertEqual(seen.pause.seconds_from(1000.0), self.limit_seconds)

    def test_a_missing_program_is_refused_before_anything_runs(self) -> None:
        missing = {**self.declaration(), "start": [str(self.root / "no-such-program"), "{model}"]}
        if self.feed == "file":
            missing["start"] = [str(self.root / "no-such-program"), "{model}", "{input_file}"]
        adapter = AgentAdapter(parse_definition("agent", missing), self.environ)
        with self.assertRaisesRegex(AdapterError, "not installed"):
            adapter.start(self.assignment(self.succeed), self.folder)

    def test_the_prompt_arrives_whole_and_is_never_run(self) -> None:
        self.run_to_end(f"{self.receive}\n{self.succeed}")
        self.assertEqual((self.work / "got").read_text(), "-x; $(touch hacked)\n../y")
        self.assertFalse((self.work / "hacked").exists())


class TextAgent:
    limit = "import sys; print('fatal: usage limit reached', file=sys.stderr); raise SystemExit(75)"
    limit_seconds = 3600.0
    declared = {"quota": {"exit": [75], "error_output": "usage limit reached", "pause": "1h"}}


class ArgumentAgentTest(TextAgent, AgentContract, unittest.TestCase):
    feed = "argument"
    receive = "import sys; from pathlib import Path; Path('got').write_text(sys.argv[2], encoding='utf-8')"


class FileAgentTest(TextAgent, AgentContract, unittest.TestCase):
    feed = "file"
    receive = (
        "import sys; from pathlib import Path; "
        "Path('got').write_text(Path(sys.argv[2]).read_text(encoding='utf-8'), encoding='utf-8')"
    )

    def declaration(self) -> dict[str, object]:
        program = str(self.root / "program.py")
        return {**super().declaration(), "start": [sys.executable, program, "{model}", "{input_file}"]}


class EventAgentTest(AgentContract, unittest.TestCase):
    feed = "stdin"
    receive = (
        "import sys; from pathlib import Path; Path('got').write_text(sys.stdin.read(), encoding='utf-8')"
    )
    succeed = (
        "import sys; "
        'sys.stdout.write(\'{"type":"start","session_id":"s-1"}\\n\'); '
        'sys.stdout.write(\'{"type":"result","usage":{"tokens":7}}\'); '
        "sys.stdout.flush()"
    )
    limit = (
        "import sys; "
        'print(\'{"type":"start","session_id":"s-1"}\', flush=True); '
        'print(\'{"type":"error","code":"usage_limit","resets_at":1600}\', flush=True); '
        "raise SystemExit(1)"
    )
    limit_seconds = 600.0
    declared = {
        "resume": [sys.executable, "{account_home}/program.py", "resume", "{session}"],
        "events": "json_lines",
        "session": {"field": "session_id"},
        "ended": {"event": {"type": "result"}},
        "quota": {
            "event": {"type": "error", "code": "usage_limit"},
            "reset_field": "resets_at",
            "pause": "1h",
        },
        "login": {"event": {"type": "error", "code": "unauthorized"}},
        "usage": {"event": {"type": "result"}, "field": "usage"},
    }

    def test_session_and_usage_come_from_events(self) -> None:
        seen = self.run_to_end(self.succeed)
        self.assertEqual((seen.session, seen.usage), ("s-1", {"tokens": 7}))

    def test_the_session_survives_a_limit(self) -> None:
        self.assertEqual(self.run_to_end(self.limit).session, "s-1")

    def test_exit_zero_without_the_final_event_is_a_crash(self) -> None:
        self.assertIs(self.run_to_end('print(\'{"type":"start"}\', flush=True)').cause, Cause.CRASH)

    def test_a_limit_quoted_in_a_message_is_prose(self) -> None:
        quoted = json.dumps({"type": "text", "text": '{"type":"error","code":"usage_limit"}'})
        self.assertIsNone(self.run_to_end(f"print({quoted!r}, flush=True); raise SystemExit(1)").pause)

    def test_a_refused_login_waits_for_a_person(self) -> None:
        seen = self.run_to_end(
            'print(\'{"type":"error","code":"unauthorized"}\', flush=True); raise SystemExit(1)'
        )
        assert seen.pause is not None
        self.assertEqual((seen.cause, seen.pause.seconds_from(0.0)), (Cause.LOGIN, None))

    def test_a_session_is_resumed_with_its_own_command(self) -> None:
        script = (
            "import sys; from pathlib import Path\n"
            "Path('arguments').write_text(' '.join(sys.argv[1:]) + '\\n', encoding='utf-8')\n"
            f"{self.succeed}\n"
        )
        self.program(script)
        common = self.common()
        assignment = Assignment(session="s-1", account_home=str(self.root), model="model-a", **common)
        handle = self.adapter().start(assignment, self.folder)
        self.assertTrue(handle.process.wait(5))
        self.assertEqual((self.work / "arguments").read_text(), "resume s-1\n")


class CommandTest(AdapterContract, unittest.TestCase):
    def adapter(self) -> Adapter:
        return CommandAdapter(self.environ)

    def assignment(self, script: str) -> Assignment:
        return self.steps(Step("check", (sys.executable, self.program(script))))

    def steps(self, *steps: Step, variants: tuple[str, ...] = ()) -> Assignment:
        return Assignment(steps=steps, variants=variants, **self.common())

    def run_steps(self, assignment: Assignment) -> Observation:
        handle = self.adapter().start(assignment, self.folder)
        self.assertTrue(handle.process.wait(10))
        return self.adapter().observe(handle)

    def test_every_step_and_variant_is_listed(self) -> None:
        capture = (
            "import sys; sys.stdout.buffer.write(sys.argv[1].encode() + b'\\n'); "
            "sys.stdout.buffer.flush(); raise SystemExit(0 if sys.argv[1] != 'phone' else 1)"
        )
        seen = self.run_steps(
            self.steps(
                Step("build", (sys.executable, "-c", "")),
                Step("capture", (sys.executable, "-c", capture, "{variant}")),
                Step(
                    "publish", (sys.executable, "-c", "from pathlib import Path; Path('published').touch()")
                ),
                variants=("phone", "desktop"),
            )
        )
        listed = [(step.name, step.variant, step.status) for step in seen.steps]
        self.assertEqual(
            listed,
            [
                ("build", "", "passed"),
                ("capture", "phone", "failed"),
                ("capture", "desktop", "passed"),
                ("publish", "", "skipped"),
            ],
        )
        self.assertIs(seen.cause, Cause.EXIT)
        self.assertFalse((self.work / "published").exists())
        output = (self.folder / "process" / "output").read_bytes()
        self.assertEqual(output[seen.steps[2].start : seen.steps[2].end], b"desktop\n")

    def test_a_step_that_cannot_start_is_not_a_failed_check(self) -> None:
        seen = self.run_steps(self.steps(Step("check", ("no-such-program",))))
        self.assertEqual((seen.cause, seen.steps[0].status), (Cause.LAUNCH, "launch"))

    def test_hostile_variant_is_one_argument(self) -> None:
        hostile = "; $(touch hacked)\n../-x"
        emit = "import sys; sys.stdout.buffer.write(sys.argv[1].encode()); sys.stdout.buffer.flush()"
        assignment = self.steps(Step("show", (sys.executable, "-c", emit, "{variant}")), variants=(hostile,))
        self.run_steps(assignment)
        self.assertEqual((self.folder / "process" / "output").read_text(encoding="utf-8"), hostile)
        self.assertFalse((self.work / "hacked").exists())


class ProcessTest(unittest.TestCase):
    def test_a_process_of_another_boot_has_ended(self) -> None:
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        (root / "begun").mkdir()
        (root / "identity").write_text(f"{os.getpid()} {start_time(os.getpid())}\nanother-boot\n")
        found = attach(root)
        assert isinstance(found, GroupProcess)
        self.assertFalse(found.is_running)

    def test_stopping_a_job_ends_a_grandchild_process(self) -> None:
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        work = root / "work"
        work.mkdir()
        grandchild_code = "import time; time.sleep(30)"
        child_code = (
            "import subprocess, sys, time\n"
            "from pathlib import Path\n"
            f"grand = subprocess.Popen([sys.executable, '-c', {grandchild_code!r}])\n"
            "Path('grandchild').write_text(str(grand.pid), encoding='ascii')\n"
            "time.sleep(30)\n"
        )
        parent_code = (
            "import subprocess, sys, time\n"
            f"subprocess.Popen([sys.executable, '-c', {child_code!r}])\n"
            "time.sleep(30)\n"
        )
        process = launch(Launch((sys.executable, "-c", parent_code), work, os.environ), root / "proc")
        self.addCleanup(process.stop, 0)
        wait_until(lambda: (work / "grandchild").exists() and (work / "grandchild").read_text().strip())
        grandchild_pid = int((work / "grandchild").read_text())
        self.assertFalse(is_gone(grandchild_pid))
        process.stop(0)
        self.assertFalse(process.is_running)
        wait_until(lambda: is_gone(grandchild_pid), 3)

    def test_reattaching_after_the_launching_worker_is_killed(self) -> None:
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        work = root / "work"
        work.mkdir()
        proc_folder = root / "proc"
        job_code = (
            "import time\n"
            "from pathlib import Path\n"
            "Path('started').touch()\n"
            "while not Path('go').exists(): time.sleep(0.01)\n"
        )
        worker_code = (
            "import os, sys, time\n"
            "from pathlib import Path\n"
            f"sys.path.insert(0, {str(Path(__file__).resolve().parents[2] / 'src')!r})\n"
            "from astronous.adapters.process import Launch, launch\n"
            f"launch(Launch((sys.executable, '-c', {job_code!r}), Path({str(work)!r}), os.environ), Path({str(proc_folder)!r}))\n"
            "Path('launched').touch()\n"
            "time.sleep(30)\n"
        )
        worker = subprocess.Popen([sys.executable, "-c", worker_code], cwd=work)
        try:
            wait_until(lambda: (work / "launched").exists() and (work / "started").exists(), 10)
            worker.kill()
            worker.wait(5)
        finally:
            if worker.poll() is None:
                worker.kill()
                worker.wait(5)
        attached = attach(proc_folder)
        assert attached is not None
        self.addCleanup(attached.stop, 0)
        self.assertTrue(attached.is_running)
        (work / "go").touch()
        self.assertTrue(attached.wait(10))
        self.assertEqual(attached.exit_code(), 0)


if __name__ == "__main__":
    unittest.main()
