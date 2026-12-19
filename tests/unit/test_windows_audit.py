"""What Windows does otherwise, and what the factory promises all the same. It starts no real agent and uses no network.

A test with a mark states a promise that Windows cannot keep, so it is an expected failure there; docs/WINDOWS_AUDIT.md
explains it. If a change keeps it after all, the run on Windows reports an unexpected success: take the mark off.
"""

import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

import astronous
from astronous.adapters import command, steps
from astronous.adapters.process import Launch, launch
from astronous.cli.remote import _areas
from astronous.common.access import make_private
from astronous.common.errors import AdapterError
from astronous.common.files import read_json, read_yaml, write_json
from astronous.common.groups import Group
from astronous.common.paths import own_command
from astronous.common.trees import remove_tree
from astronous.coordinator.blobs import BlobStore
from astronous.coordinator.server import open_server
from astronous.coordinator.service import _read_secret
from astronous.delivery.host import git as host_git
from astronous.delivery.host.folder import FolderFactory
from astronous.delivery.host.model import Delivery, HostUnavailableError
from astronous.delivery.host.secret import Secret, read_secret
from astronous.delivery.host.settings import SecretSource, Webhook
from astronous.delivery.host.webhook import Doorbell
from astronous.engine.state.model import Branch, Request
from astronous.engine.state.store import RequestStore
from astronous.execution.workspaces.environment import command_environment
from astronous.execution.workspaces.model import Project
from astronous.interface.onboarding.commands import parse_commands
from astronous.interface.onboarding.doctor import _secrets
from astronous.interface.onboarding.host import RealHost
from astronous.knowledge.lessons.extract import find_paths
from astronous.knowledge.messaging.model import Message
from astronous.knowledge.messaging.store import MessageStore
from astronous.knowledge.rulebook.fields import _arguments
from astronous.knowledge.rulebook.process import run_limited
from astronous.planning.context_pack.text import mask_prefixes
from astronous.quality import findings, mutation, visual_check
from astronous.quality.evaluation.agents import environment as named_environment
from astronous.quality.evaluation.checks import TOOL_VARIABLES
from astronous.quality.evaluation.process import Program
from astronous.quality.evaluation.process import run as run_program
from astronous.quality.evaluation.trees import Tree, remove
from astronous.quality.findings.intake import _finding
from astronous.quality.findings.model import Review
from astronous.quality.findings.process import Limits
from astronous.quality.findings.proof import _command
from astronous.quality.findings.tree import UNKNOWN, FolderTree
from astronous.quality.merge_train.runner import CommandRunner, RunRequest, Scope, Status
from astronous.quality.merge_train.testing import _mentions
from astronous.quality.mutation.config import _command as mutation_command
from astronous.quality.mutation.process import run_command
from astronous.quality.programs import visible_variables
from astronous.quality.roles.scope import outside
from astronous.routing.usage.sources import _task
from astronous.safety import cleanup
from astronous.safety.cleanup.worktrees import _is_inside
from astronous.safety.guard import Event, build_policy, evaluate
from astronous.safety.guard import Scope as GuardScope
from astronous.safety.sandbox.environment import allowed_environment
from astronous.safety.secrets_gate import cli as secrets_cli
from astronous.worker.agent_jobs import _copy_attachments
from astronous.worker.copies import _link
from astronous.worker.folders import JobFolders
from astronous.worker.spool import Spool
from astronous.worker.workspace import Repository
from tests.unit.workspaces_world import PoolCase, git

_IS_WINDOWS = sys.platform == "win32"
_SOURCES = Path(astronous.__file__).resolve().parents[1]
_WAIT_S = 20
_SUBJECT = "price € 5"
"""Its UTF-8 bytes decode to other letters in an ANSI code page such as cp1252."""
_ARROW = "→"
"""No ANSI code page of Western Europe has it, so writing it there fails."""
_HOME = r"C:\Users\agent"


def breaks_on_windows(test: Callable[..., None]) -> Callable[..., None]:
    """Mark a promise that Windows cannot keep; the audit line next to the test name says why."""
    return unittest.expectedFailure(test) if _IS_WINDOWS else test


class _Folder(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()

    def make_read_only(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"object")
        path.chmod(stat.S_IREAD)
        self.addCleanup(_make_writable, path)

    def run_python(
        self, *arguments: str, given: str = "", without: Sequence[str] = ()
    ) -> "subprocess.CompletedProcess[bytes]":
        """Run this Python as a user who never set PYTHONUTF8."""
        environment = {name: value for name, value in os.environ.items() if name not in without}
        settings = {"PYTHONUTF8": "0", "PYTHONPATH": str(_SOURCES), "LC_ALL": "C.UTF-8"}
        return subprocess.run(
            [sys.executable, *arguments],
            env={**environment, **settings, "ASTRONOUS_HOME": str(self.folder)},
            input=given.encode(),
            capture_output=True,
            timeout=_WAIT_S,
        )


class OutputTest(_Folder):
    """Programs run as a user without PYTHONUTF8 runs them: what they print goes to a pipe in the ANSI code page."""

    def test_worker_reads_git_output_as_utf8_whatever_the_locale(self) -> None:
        _commit(self.folder, _SUBJECT)
        code = (
            "import sys\nfrom pathlib import Path\nfrom astronous.worker.git import attempt\n"
            "print(ascii(attempt(Path(sys.argv[1]), 'log', '-1', '--format=%s').stdout))"
        )
        self.assertEqual(
            self.run_python("-c", code, str(self.folder)).stdout.strip(), ascii(_SUBJECT + "\n").encode()
        )

    def test_an_agent_reads_a_message_with_any_letter(self) -> None:
        MessageStore(self.folder).save(_message("agent", text=_ARROW))
        done = self.run_python(
            "-m", "astronous.knowledge.messaging", "--root", str(self.folder), "--now", "1", "read", "agent"
        )
        self.assertIn(_ARROW.encode(), done.stdout)

    def test_a_digest_shows_any_letter_the_command_printed(self) -> None:
        code = f"import sys; sys.stdout.buffer.write({_ARROW.encode()!r})"
        done = self.run_python(
            "-m", "astronous.observability.output_digest", "--raw", "--", sys.executable, "-c", code
        )
        self.assertEqual((done.returncode, done.stdout.strip()), (0, _ARROW.encode()))

    def test_text_from_the_standard_input_is_utf8(self) -> None:
        code = (
            "import sys\nfrom astronous.common.console import prepare_console\n"
            "prepare_console()\nprint(ascii(sys.stdin.read()))"
        )
        self.assertEqual(self.run_python("-c", code, given=_SUBJECT).stdout.strip(), ascii(_SUBJECT).encode())

    def test_the_guard_lets_an_agent_write_in_a_folder_with_any_letter(self) -> None:
        tree = self.folder / "caf\u00e9"
        scope = {"scope": {"worktree": str(tree)}, "role": "builder"}
        write_json(self.folder / "guard" / "scopes" / "job-1.json", scope)
        call = {"tool": "write", "input": {"path": str(tree / "app.txt")}, "directory": str(tree)}
        given = json.dumps(call, ensure_ascii=False)
        done = self.run_python("-m", "astronous.safety.guard", "hook", "--task", "job-1", given=given)
        self.assertEqual((done.returncode, done.stderr), (0, b""))

    def test_a_rule_script_may_print_any_letter(self) -> None:
        done = run_limited([sys.executable, "-c", f"print({_ARROW!a})"], self.folder, _WAIT_S)
        self.assertEqual((done.code, done.output.strip()), (0, _ARROW.encode()))

    def test_a_missing_program_with_any_name_counts_as_not_launched(self) -> None:
        self.assertEqual(_run_steps(self.folder, [_ARROW]), steps.NOT_LAUNCHED)


class LineEndTest(_Folder):
    def test_the_input_of_an_agent_keeps_its_line_ends(self) -> None:
        request = Launch((sys.executable, "-c", ""), self.folder, dict(os.environ), "one\ntwo\n")
        process = launch(request, self.folder / "process")
        self.assertTrue(process.wait(_WAIT_S))
        self.assertEqual((self.folder / "process" / "input").read_bytes(), b"one\ntwo\n")

    def test_a_case_file_is_the_one_that_was_hashed(self) -> None:
        Tree({"run.sh": "one\ntwo\n"}).place(self.folder)
        self.assertEqual((self.folder / "run.sh").read_bytes(), b"one\ntwo\n")

    def test_a_job_gets_the_bytes_of_the_commit_with_the_default_settings_of_git(self) -> None:
        home = self.folder / "home"
        home.mkdir()
        converts = "true" if _IS_WINDOWS else "false"  # What the installer of Git chooses on each system.
        (home / ".gitconfig").write_text(f"[core]\n\tautocrlf = {converts}\n", encoding="utf-8")
        repository, commit = _repository(self.folder, {"run.sh": "one\ntwo\n"})
        with mock.patch.dict(os.environ, HOME=str(home)):
            repository.check_out(commit, self.folder / "tree")
        self.assertEqual((self.folder / "tree" / "run.sh").read_bytes(), b"one\ntwo\n")


class OpenFileTest(_Folder):
    @breaks_on_windows
    def test_a_file_open_for_reading_can_still_be_replaced(self) -> None:
        path = self.folder / "state.json"
        write_json(path, {"round": 1})
        with path.open("rb"):
            write_json(path, {"round": 2})
        self.assertEqual(read_json(path), {"round": 2})

    def test_a_file_is_replaced_as_soon_as_its_reader_is_done(self) -> None:
        path = self.folder / "state.json"
        write_json(path, {"round": 1})
        reader = path.open("rb")
        self.addCleanup(reader.close)
        threading.Timer(0.3, reader.close).start()
        write_json(path, {"round": 2})
        self.assertEqual(read_json(path), {"round": 2})

    def test_evidence_that_exists_can_be_stored_again_while_somebody_reads_it(self) -> None:
        store, sha256 = self._store(b"image")
        with store.find(sha256).open("rb"):
            self.assertFalse(store.save(sha256, io.BytesIO(b"image"), 5))

    def test_evidence_somebody_reads_does_not_keep_the_rest_on_disk(self) -> None:
        store, first = self._store(b"image")
        second = hashlib.sha256(b"other").hexdigest()
        store.save(second, io.BytesIO(b"other"), 5)
        with store.find(first).open("rb"):
            store.remove([first, second])
        self.assertFalse(store.has(second))

    def test_a_result_is_forgotten_while_its_evidence_is_being_sent(self) -> None:
        evidence = self.folder / "image.png"
        evidence.write_bytes(b"image")
        sha256 = hashlib.sha256(b"image").hexdigest()
        spool = Spool(self.folder / "spool", lambda: 0.0)
        spool.put({"key": "job", "token": "token-1", "evidence": [{"sha256": sha256}]}, {sha256: evidence})
        with (self.folder / "spool" / "evidence" / sha256).open("rb"):
            spool.drop(["job"])
        self.assertFalse(spool.has("token-1"))

    def _store(self, content: bytes) -> tuple[BlobStore, str]:
        store, sha256 = BlobStore(self.folder / "blobs"), hashlib.sha256(content).hexdigest()
        store.save(sha256, io.BytesIO(content), len(content))
        return store, sha256


class ReadOnlyTest(_Folder):
    """Git keeps its objects read-only, and Windows does not delete a read-only file."""

    def test_a_discarded_workspace_is_removed(self) -> None:
        self.make_read_only(self.folder / "tree" / ".git" / "objects" / "ab" / "cdef")
        self.assertTrue(remove_tree(self.folder / "tree"))

    def test_the_folder_of_a_finished_job_is_removed(self) -> None:
        folders = JobFolders(self.folder / "work")
        job = folders.create({"key": "job", "token": "token-1", "spec": {"subject": "request/web-shop"}})
        self.make_read_only(job.path / "tree" / ".git" / "objects" / "ab" / "cdef")
        folders.close(job)
        self.assertFalse(job.path.exists())

    def test_a_tree_is_checked_out_again_over_an_older_one(self) -> None:
        repository, commit = _repository(self.folder, {"app.txt": "one"})
        self.make_read_only(self.folder / "tree" / ".git" / "objects" / "ab" / "cdef")
        repository.check_out(commit, self.folder / "tree")
        self.assertEqual((self.folder / "tree" / "app.txt").read_bytes(), b"one")

    def test_a_file_an_agent_deleted_is_deleted_from_a_case_too(self) -> None:
        self.make_read_only(self.folder / "case" / "locked.txt")
        remove(self.folder / "case")
        self.assertFalse((self.folder / "case").exists())


class NameTest(_Folder):
    """Windows ignores case and a final dot in file names, and keeps names such as `nul` for devices."""

    def test_recipients_that_differ_in_case_have_their_own_inbox(self) -> None:
        store = MessageStore(self.folder)
        store.save(_message("Agent-a"))
        self.assertEqual(store.inbox("agent-a"), [])

    def test_a_recipient_ending_in_a_dot_has_its_own_inbox(self) -> None:
        store = MessageStore(self.folder)
        store.save(_message("agent-a."))
        self.assertEqual(store.inbox("agent-a"), [])

    def test_a_recipient_named_like_a_device_keeps_its_messages(self) -> None:
        store = MessageStore(self.folder)
        store.save(_message("nul"))
        self.assertEqual([message.id for message in store.inbox("nul")], ["message-1"])

    def test_request_ids_that_differ_in_case_are_different_requests(self) -> None:
        store = RequestStore(self.folder)
        store.create(Request("web-shop", "check", Branch("work/web-shop")))
        self.assertIsNone(store.find("WEB-SHOP"))

    def test_deliveries_that_differ_in_case_are_different_deliveries(self) -> None:
        factory = FolderFactory(self.folder)
        for request in ("A-1", "a-1"):
            factory.deliver(Delivery(request, "title"))
        self.assertEqual(len(list(factory.deliveries())), 2)

    def test_an_attachment_named_with_a_time_reaches_the_agent(self) -> None:
        self.assertEqual(self._attach("log 10:30.txt"), [b"content"])

    def test_attachments_that_differ_in_case_both_reach_the_agent(self) -> None:
        self.assertEqual(self._attach("A.png", "a.png"), [b"content"] * 2)

    def test_branches_that_differ_in_case_do_not_stop_a_fetch(self) -> None:
        self.assertEqual(self._fetch("Feature", "feature"), ["Feature", "feature", "main"])

    def test_a_branch_named_like_a_device_does_not_stop_a_fetch(self) -> None:
        self.assertEqual(self._fetch("work/nul"), ["main", "work/nul"])

    def test_a_branch_with_a_quote_does_not_stop_a_fetch(self) -> None:
        self.assertEqual(self._fetch('say-"hi"'), ["main", 'say-"hi"'])

    def _fetch(self, *branches: str) -> list[str]:
        """Fetch branches that exist only in the packed references of the remote, as a code host keeps them."""
        origin_copy, commit = _repository(self.folder, {"app.txt": "one"})
        origin = self.folder / "origin"
        git(origin, "pack-refs", "--all")
        with (origin / ".git" / "packed-refs").open("a", encoding="utf-8", newline="\n") as packed:
            packed.writelines(f"{commit} refs/heads/{branch}\n" for branch in branches)
        repository = Repository(origin_copy.path, origin.as_uri())
        repository.fetch()
        return sorted(git(repository.path, "for-each-ref", "--format=%(refname:lstrip=2)").split())

    def _attach(self, *names: str) -> list[bytes]:
        sha256 = hashlib.sha256(b"content").hexdigest()
        attachments = [{"name": name, "sha256": sha256} for name in names]
        context: Any = SimpleNamespace(
            job=SimpleNamespace(input={"attachments": attachments}),
            tools=SimpleNamespace(fetch_attachment=lambda _: b"content"),
            path=self.folder,
        )
        for path in _copy_attachments(context):
            self.addCleanup(_make_writable, path)
        return [path.read_bytes() for path in (self.folder / "attachments").iterdir()]


class PathTest(_Folder):
    def test_a_private_folder_is_masked_also_when_written_with_slashes(self) -> None:
        user_home = self.folder / "person-a"
        masked = mask_prefixes(f"see {user_home.as_posix()}/notes.md", {str(user_home): "<user>"})
        self.assertEqual(masked, "see <user>/notes.md")

    def test_the_folder_of_a_run_leaves_its_output_also_when_written_with_slashes(self) -> None:
        tree = self._tree()
        self.assertEqual(tree._without_noise(f"{self.folder.as_posix()}/a.py failed"), "/a.py failed")

    def test_an_area_written_with_the_separator_of_the_system_holds_its_files(self) -> None:
        self.assertEqual(outside(["src/app/a.py"], tuple(_areas([str(Path("src", "app"))]))), [])

    def test_a_finding_names_the_file_git_names(self) -> None:
        names = ("severity", "reach", "axis", "problem", "fix", "anchor_kind", "anchor")
        given = {
            **dict.fromkeys(names, "x"),
            "file": str(Path("src", "a.py")),
            "line": 1,
            "false_delivery": False,
        }
        self.assertEqual(_finding(Review("review", "provider-a", ""), given, given).file, "src/a.py")

    def test_a_compiler_path_names_the_file_git_names(self) -> None:
        self.assertTrue(_mentions((str(self.folder / "src" / "a.c"),), "src/a.c"))

    def test_a_path_in_a_log_is_found(self) -> None:
        written = str(Path("src", "ui", "form.py"))
        self.assertEqual([Path(found) for found in find_paths(f"error in {written}")], [Path(written)])

    def test_a_task_is_named_by_the_last_folder_only(self) -> None:
        spec: Any = SimpleNamespace(task_field="dir", task_pattern=re.compile("([^/]+)$"))
        self.assertEqual(_task(spec, {"dir": str(self.folder / "request-1")}), "request-1")

    def test_a_rule_command_keeps_its_path(self) -> None:
        self._assert_keeps_path(_arguments)

    def test_a_proof_command_keeps_its_path(self) -> None:
        self._assert_keeps_path(_command)

    def test_a_mutation_command_keeps_its_path(self) -> None:
        self._assert_keeps_path(mutation_command)

    def test_a_gate_command_keeps_its_path(self) -> None:
        self._assert_keeps_path(lambda text: parse_commands({"test": text})["test"])

    def test_a_file_deep_in_a_repository_is_checked_out(self) -> None:
        deep = "/".join(["folder-with-a-long-name"] * 11)
        repository, commit = _repository(self.folder, {"app.txt": "one"}, deep=f"{deep}/app.txt")
        repository.check_out(commit, self.folder / "tree")
        self.assertTrue((self.folder / "tree" / deep / "app.txt").is_file())

    def _assert_keeps_path(self, split: Callable[[str], Sequence[str]]) -> None:
        program = str(Path("tools", "check"))
        self.assertEqual(list(split(f"{program} src")), [program, "src"])

    def _tree(self) -> FolderTree:
        return FolderTree(self.folder, os.environ, Limits(_WAIT_S, 1000), 1000, lambda _argv, _folder: "")


class ProgramTest(_Folder):
    def test_the_command_for_messages_starts_with_a_program_of_the_system(self) -> None:
        with mock.patch.dict(os.environ, PATH=os.defpath):
            self.assertIsNotNone(shutil.which(own_command("knowledge.messaging")[0]))

    def test_a_step_finds_a_program_the_way_a_terminal_does(self) -> None:
        _write_program(self.folder / "bin", "tool")
        self.assertEqual(_run_steps(self.folder, ["tool"], self.folder / "bin"), 0)

    def test_nothing_in_an_argument_runs_as_a_command(self) -> None:
        _write_program(self.folder / "bin", "agent")
        arguments = (str(self.folder / "bin" / "agent"), 'say "hello&echo x>mark')
        with suppress(AdapterError):  # To refuse such an argument is a fix too.
            process = launch(Launch(arguments, self.folder, dict(os.environ)), self.folder / "process")
            self.assertTrue(process.wait(_WAIT_S))
        self.assertFalse((self.folder / "mark").exists())

    def test_a_rule_command_is_looked_up_in_the_folder_where_it_runs(self) -> None:
        _write_program(self.folder / "bin", "tool")
        self.assertEqual(run_limited(["bin/tool"], self.folder, _WAIT_S).code, 0)

    def test_a_rule_is_read_without_the_name_of_the_user(self) -> None:
        arguments = ("-m", "astronous.knowledge.rulebook", "--home", str(self.folder), "list")
        self.assertEqual(self.run_python(*arguments, without=_USER_NAMES).returncode, 0)

    def test_cleanup_is_imported_without_the_name_of_the_user(self) -> None:
        self.assertEqual(
            self.run_python("-c", "import astronous.safety.cleanup", without=_USER_NAMES).returncode, 0
        )

    def test_a_prepare_command_finds_the_home_of_the_user(self) -> None:
        project = Project("web-shop", self.folder)
        self._assert_finds_home(command_environment(project))

    def test_an_evaluation_check_finds_the_home_of_the_user(self) -> None:
        self._assert_finds_home(named_environment(TOOL_VARIABLES))

    def test_a_proof_command_finds_the_home_of_the_user(self) -> None:
        names = read_yaml(_defaults(findings))["environment"]
        self._assert_finds_home(visible_variables(names, os.environ))

    def _assert_finds_home(self, environment: Mapping[str, str]) -> None:
        code = "from pathlib import Path; Path.home()"
        done = subprocess.run(
            [sys.executable, "-c", code], env=dict(environment), capture_output=True, timeout=_WAIT_S
        )
        self.assertEqual((done.returncode, done.stderr), (0, b""))


class ProcessTest(_Folder):
    @breaks_on_windows
    def test_asking_a_group_to_end_lets_its_program_tidy_up(self) -> None:
        mark = self.folder / "tidied"
        program = (
            "import signal, sys, time\nfrom pathlib import Path\n"
            "def leave(*_):\n    Path(sys.argv[1]).write_bytes(b'yes')\n    sys.exit(0)\n"
            "signal.signal(signal.SIGTERM, leave)\nprint('ready', flush=True)\ntime.sleep(60)\n"
        )
        group = Group([sys.executable, "-c", program, str(mark)], stdout=subprocess.PIPE)
        self.addCleanup(group.wait)
        self.addCleanup(group.end_now)
        assert group.stdout is not None
        self.addCleanup(group.stdout.close)
        self.assertEqual(group.stdout.readline().strip(), b"ready")
        group.ask_to_end()
        group.wait(_WAIT_S)
        self.assertTrue(mark.exists())

    def test_a_step_the_factory_ends_counts_as_killed(self) -> None:
        group = Group([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(group.wait)
        group.end_now()
        self.assertIn(group.wait(_WAIT_S), command._KILLED)

    @breaks_on_windows
    def test_a_killed_step_counts_as_killed(self) -> None:
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(process.wait)
        process.kill()
        self.assertIn(process.wait(_WAIT_S), command._KILLED)

    @breaks_on_windows
    def test_a_proof_that_was_killed_proves_nothing(self) -> None:
        tree = FolderTree(self.folder, os.environ, Limits(_WAIT_S, 1000), 1000, lambda _argv, _folder: "")
        self.assertEqual(
            tree.run([sys.executable, "-c", "import os; os.kill(os.getpid(), 9)"]).result, UNKNOWN
        )

    def test_a_mutation_command_runs_to_its_end(self) -> None:
        done = run_command([sys.executable, "-c", ""], self.folder, os.environ, _WAIT_S)
        self.assertEqual(done.returncode, 0)

    def test_an_evaluation_program_runs_to_its_end(self) -> None:
        done = run_program(Program([sys.executable, "-c", ""], self.folder, os.environ, _WAIT_S))
        self.assertEqual(done.returncode, 0)

    def test_a_batch_runner_that_hangs_is_a_machine_failure(self) -> None:
        runner = CommandRunner([sys.executable, "-c", "import time; time.sleep(5)"], 0.2, self.folder)
        answer = runner(RunRequest(1, 1, str(self.folder), "base", "commit", Scope.FULL))
        self.assertIs(answer.status, Status.INFRASTRUCTURE_ERROR)

    def test_a_git_command_that_hangs_means_the_host_is_away(self) -> None:
        sleeper = Group([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(sleeper.wait)
        self.addCleanup(sleeper.kill)
        with mock.patch.object(host_git, "SECONDS_PER_COMMAND", 0.1), self.assertRaises(HostUnavailableError):
            host_git._wait(sleeper, "fetch")


class AccessTest(_Folder):
    def test_a_secret_only_its_owner_reads_is_accepted(self) -> None:
        path = self.folder / "token"
        path.write_text("secret-value\n", encoding="utf-8")
        make_private(path)
        self.assertEqual(read_secret(SecretSource(file=path), {}).reveal(), "secret-value")

    def test_doctor_warns_about_a_secret_that_others_can_read(self) -> None:
        path = self.folder / "secrets" / "worker"
        path.parent.mkdir()
        path.write_text("secret-value\n", encoding="utf-8")
        _let_everyone_read(path)
        self.assertEqual([check.status for check in _secrets(RealHost(), self.folder)], ["fail"])

    def test_a_second_coordinator_cannot_take_the_port(self) -> None:
        nothing: Any = SimpleNamespace()
        with open_server("127.0.0.1", 0, nothing, nothing) as first, self.assertRaises(OSError):
            open_server("127.0.0.1", first.server_address[1], nothing, nothing).server_close()

    def test_a_second_doorbell_cannot_take_the_port(self) -> None:
        with Doorbell(Webhook("127.0.0.1", 0, SecretSource()), Secret("shared"), lambda: None) as first:
            taken = Webhook("127.0.0.1", first.port, SecretSource())
            with self.assertRaises(OSError):
                Doorbell(taken, Secret("shared"), lambda: None)._server.server_close()


class WorkspaceTest(PoolCase):
    def test_an_interrupted_preparation_leaves_no_copy(self) -> None:
        with (
            mock.patch.object(type(self.pool), "_fill", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.pool.lease(self.ask("job-1"))
        self.assertEqual(self.states(), [])


class WindowsTextTest(_Folder):
    def test_the_guard_sees_a_credential_behind_a_relative_path(self) -> None:
        self.assertFalse(self._allows(r"type .ssh\id_rsa"))

    def test_the_guard_knows_the_home_of_a_user_without_the_variable_home(self) -> None:
        self.assertFalse(self._allows('rm -rf "$HOME"'))

    def test_the_guard_reads_the_drives_of_git_bash(self) -> None:
        self.assertFalse(self._allows("rm -rf /c/Users/agent"))

    def test_the_guard_sees_what_powershell_writes(self) -> None:
        self.assertFalse(self._allows(r"Set-Content C:\work\tree\AGENTS.md x"))

    def test_the_guard_protects_a_worktree_in_any_case(self) -> None:
        self.assertFalse(self._allows(r"git -C C:\work\FROZEN-1 reset --hard"))

    def test_a_program_works_in_a_folder_written_in_another_case(self) -> None:
        self.assertTrue(_is_inside(r"c:\work\tree\src", Path(r"C:\Work\Tree")))

    def test_cleanup_never_ends_a_connection(self) -> None:
        protected = re.compile(read_yaml(_defaults(cleanup))["processes"]["protected_commands"])
        self.assertRegex(r'"C:\Windows\System32\OpenSSH\ssh.exe" machine-a', protected)

    def test_a_patch_written_by_powershell_is_searched_for_secrets(self) -> None:
        patch = self.folder / "change.patch"
        line = "+key = '" + "AKIA" + "Q3EGRIFZ7XVBNMLK" + "'"
        text = f"diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -0,0 +1 @@\n{line}\n"
        answers = []
        for encoding in ("utf-8", "utf-16"):
            patch.write_text(text, encoding=encoding)
            answers.append(secrets_cli.main(["patch", str(patch)], stdout=io.BytesIO()))
        self.assertEqual(answers, [1, 1])

    def test_a_secret_saved_by_notepad_is_accepted(self) -> None:
        path = self.folder / "operator"
        path.write_text("a-secret-long-enough", encoding="utf-8-sig")
        self.assertEqual(_read_secret(path), "a-secret-long-enough")

    @unittest.skipUnless(_IS_WINDOWS, "reason: only Windows finds a variable in another case")
    def test_a_variable_is_passed_on_in_the_case_windows_shows(self) -> None:
        found = allowed_environment({"PROGRAMFILES": r"C:\Program Files"}, ("ProgramFiles",), {})
        self.assertEqual(list(found), ["PROGRAMFILES"])

    @unittest.skipUnless(_IS_WINDOWS, "reason: only Windows asks for a privilege to make a link")
    def test_a_job_starts_for_a_user_who_may_not_make_links(self) -> None:
        refusal = OSError(22, "a required privilege is not held by the client", None, 1314)
        target = self.folder / "copy"
        target.mkdir()
        with mock.patch.object(Path, "symlink_to", side_effect=refusal):
            _link(self.folder / "job" / "tree", target)
        self.assertTrue((self.folder / "job" / "tree").is_dir())

    def test_a_mutation_the_windows_compiler_refuses_is_a_compile_error(self) -> None:
        languages = read_yaml(_defaults(mutation))["languages"].values()
        patterns = [rule["compile_error_pattern"] for rule in languages if rule.get("compile_error_pattern")]
        self.assertRegex("a.cpp(12): error C2065: undeclared identifier", "|".join(patterns))

    def test_a_crash_code_is_read_as_windows_prints_it(self) -> None:
        catalog = read_yaml(_defaults(visual_check).with_name("default_catalog.yaml"))
        self.assertRegex("exit_code=-1073741819", catalog["exit_pattern"])

    def _allows(self, text: str) -> bool:
        event = Event(
            action="command",
            command=text,
            current_dir=r"C:\work\tree",
            environment={"USERPROFILE": _HOME},
            scope=GuardScope(worktree=r"C:\work\tree") if "AGENTS" in text else GuardScope(),
        )
        policy = build_policy({"protected_worktrees": ["frozen-*"]})
        return evaluate(event, policy, lambda path: path).allowed


_USER_NAMES = ("LOGNAME", "USER", "LNAME", "USERNAME")


def _run_steps(folder: Path, program: Sequence[str], place: Path | None = None) -> int:
    write_json(folder / steps.PLAN, [{"order": 0, "name": "check", "variant": "", "command": list(program)}])
    path = os.pathsep.join(filter(None, (str(place or ""), os.environ.get("PATH", os.defpath))))
    return subprocess.run(
        [sys.executable, "-I", steps.__file__, str(folder)],
        env={**os.environ, "PATH": path, "LC_ALL": "C.UTF-8"},
        capture_output=True,
        timeout=_WAIT_S,
    ).returncode


def _write_program(folder: Path, name: str) -> None:
    """Write a program that Linux starts by its first line and Windows by the end of its name."""
    folder.mkdir()
    program = folder / name
    program.write_text(f"#!{sys.executable}\n", encoding="utf-8")
    program.chmod(0o755)
    program.with_suffix(".cmd").write_text("@exit /b 0\n", encoding="utf-8")


def _repository(folder: Path, files: Mapping[str, str], deep: str = "") -> tuple[Repository, str]:
    """Return a copy of a new repository and its commit. `deep` is a file only Git writes, at any depth."""
    origin = folder / "origin"
    origin.mkdir()
    git(origin, "init", "--quiet", "--initial-branch=main")
    for name, text in files.items():
        (origin / name).write_bytes(text.encode())
    git(origin, "-c", "core.autocrlf=false", "add", "--all")
    if deep:
        blob = git(origin, "hash-object", "-w", "--", next(iter(files)))
        git(origin, "update-index", "--add", "--cacheinfo", f"100644,{blob},{deep}")
    git(origin, "commit", "--quiet", "--message=change")
    return Repository(folder / "copy.git", str(origin)), git(origin, "rev-parse", "HEAD")


def _commit(folder: Path, subject: str) -> None:
    git(folder, "init", "--quiet")
    git(folder, "commit", "--quiet", "--allow-empty", "-m", subject)


def _message(recipient: str, text: str = "hello") -> Message:
    return Message(
        id="message-1",
        recipient=recipient,
        sender="agent-b",
        owner="agent-b",
        subject="note",
        text=text,
        priority="normal",
        kind="note",
        requires_confirmation=False,
        created_at=0.0,
        deliver_after=0.0,
        deadline=100.0,
    )


def _defaults(module: Any) -> Path:
    return Path(module.__file__).with_name("defaults.yaml")


def _let_everyone_read(path: Path) -> None:
    if _IS_WINDOWS:
        subprocess.run(["icacls", str(path), "/grant", "*S-1-1-0:R"], check=True, capture_output=True)
    else:
        path.chmod(0o644)


def _make_writable(path: Path) -> None:
    if path.exists():
        path.chmod(stat.S_IREAD | stat.S_IWRITE)


if __name__ == "__main__":
    unittest.main()
