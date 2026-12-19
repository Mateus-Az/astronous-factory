"""Loading of `astronous.yaml`: what is completed, and what is refused with file, line, path, defect and fix."""

import sys
import tempfile
import unittest
from pathlib import Path

from astronous.common.errors import ConfigError
from astronous.config import Configuration, load, load_factory
from astronous.config.model import PoolMachine
from tests.unit.test_cli_home import make_home
from tests.unit.test_common_access import let_everyone_read

THREE_PROJECTS = """\
version: 1
factory:
  listen: 127.0.0.1:7410
  secrets: {worker: secrets/worker, operator: secrets/operator}
  lease: 5m
  heartbeat: 10s
  limits: {agents: 40, queued_requests: 10000}
people: {approve_batch: [owner], answer_request: [owner, maintainer], enable_account: [owner], spend: [owner]}
defaults:
  project: {flow: standard, base: origin/main, weight: 1, limits: {agents: 10}, reviewers: [code]}
  machine: {keep_free: {memory: 4GB, disk: 10GB}}
  account: {enabled: false, limits: {agents: 3}}
  gate: {uses: {cpu: 2, memory: 2GB}, timeout: 20m}
adapters:
  agent-events:
    start: [agent-cli, run, --json, --model, "{model}", --effort, "{effort}"]
    resume: [agent-cli, resume, "{session}", --json, "--model={model}", "--effort={effort}"]
    input: stdin
    environment: {AGENT_CLI_HOME: "{account_home}"}
    events: json_lines
    session: {field: session_id}
    ended: {event: {type: result}}
    quota: {event: {type: error, code: usage_limit}, reset_field: resets_at, pause: 1h}
    login: {event: {type: error, code: unauthorized}}
    usage: {event: {type: result}, field: usage}
    silence: 20m
  agent-text:
    start: [other-agent, --model, "{model}", --effort, "{effort}", --prompt-file, "{input_file}"]
    input: file
    events: none
    quota: {exit: [75], error_output: usage limit reached, pause: 1h}
providers:
  provider-a: {adapter: agent-events, models: [model-large, model-small], limits: {agents: 30}, uses: {memory: 1GB}}
  provider-b: {adapter: agent-text, models: [model-b], limits: {agents: 6}, uses: {memory: 1GB}}
accounts:
  account-a: {provider: provider-a, enabled: true, home: ~/.agent-a, machines: [machine-a, machine-b], limits: {agents: 6}}
  account-b: {provider: provider-a, home: ~/.agent-b, machines: [machine-a]}
  account-c: {provider: provider-b, enabled: true, home: ~/.agent-c, machines: [machine-a]}
machines:
  machine-a: {capacity: {agent: 12, cpu: 16, memory: 32GB}, reference: true, wrap: [systemd-run, -p, "MemoryMax={memory}"]}
  machine-b: {capacity: {agent: 2, cpu: 8, memory: 24GB, gpu: 1}, paid: true}
flows:
  standard: {builtin: standard}
  careful: {extends: standard, limits: {reworks: 1}, stages: {request.review: {deadline: 2h, attempts: 3}}}
gates:
  site-fast: {steps: {types: [npm, run, types], unit: [npm, test]}}
  site-full: {steps: {end-to-end: [npm, run, e2e]}, uses: {cpu: 4, memory: 6GB}, timeout: 45m}
  site-pages: {steps: {capture: [npm, run, capture, "{variant}"]}, variants: [desktop, phone], files: "captures/{variant}/*.png"}
  library-fast: {steps: {check: [bash, scripts/check.sh]}}
  game-scenes: {steps: {capture: [python3, tools/capture.py, "{variant}"]}, variants: [default], uses: {gpu: 1}}
projects:
  web-shop:
    repository: ssh://git.example/web-shop.git
    weight: 2
    reviewers: [code, network]
    profiles: {ui: {areas: ["src/ui/**"]}, server: {areas: ["src/server/**"]}}
    gates: {gate: site-fast, tests: site-full, evidence: site-pages}
  date-library:
    extends: web-shop
    repository: ssh://git.example/date-library.git
    limits: {agents: 4}
    reviewers: [code]
    gates: {gate: library-fast}
  puzzle-game:
    repository: ssh://git.example/puzzle-game.git
    flow: careful
    gates: {gate: library-fast, tests: library-fast, evidence: game-scenes}
rules:
  guard: {protected_branches: [main]}
  model_policy: {provider_priority: [provider-a, provider-b]}
"""

REFUSALS = (
    (
        "flow: careful",
        "flow: carefull",
        'projects.puzzle-game.flow: unknown flow "carefull"; did you mean "careful"? Known: careful, standard',
    ),
    (
        "    weight: 2",
        "    wieght: 2",
        'projects.web-shop.wieght: unknown key "wieght"; did you mean "weight"?',
    ),
    (
        "    weight: 2",
        "    weight: 2\n    weight: 3",
        "projects.web-shop.weight: repeated key; the first one is on line 54",
    ),
    (
        "    weight: 2",
        "    weight: true",
        "projects.web-shop.weight: must be a whole number, 1 or more, not True",
    ),
    (
        "[npm, test]",
        "npm test",
        "gates.site-fast.steps.unit: must be a list of arguments, such as [npm, test]; no shell runs it",
    ),
    (
        "reviewers: [code, network]",
        "reviewers: [code, image]",
        "projects.web-shop.reviewers: image needs pictures, and a request has none before its batch",
    ),
    (
        "reviewers: [code, network]",
        "reviewers: [code, netwrok]",
        "projects.web-shop.reviewers: unknown role 'netwrok'; use one of: approver, builder, code",
    ),
    ('--effort, "{effort}"', '"{efort}"', "adapters.agent-events.start: unknown placeholder 'efort'"),
    (
        "MemoryMax={memory}",
        "MemoryMax={model}",
        'machines.machine-a.wrap: unknown placeholder "model". Known: memory',
    ),
    (
        "uses: {gpu: 1}",
        "uses: {gpu: 2}",
        "gates.game-scenes.uses: no machine can offer gpu: 2; the most is 1",
    ),
    (
        "uses: {gpu: 1}",
        "uses: {tpu: 1}",
        "gates.game-scenes.uses: no machine can offer tpu: 1; the most is 0",
    ),
    (
        "uses: {gpu: 1}",
        "uses: {gpu: 1, cpu: 12}",
        "gates.game-scenes.uses: no single machine can offer all of it at once",
    ),
    (
        "uses: {cpu: 4, memory: 6GB}",
        "uses: {gpu: 1}",
        "gates.site-full.uses: no machine can offer gpu: 1; the most is 0, among the reference machines",
    ),
    (
        "memory: 32GB",
        "memory: 32",
        "machines.machine-a.capacity.memory: must be a size such as 512MB or 4GB, not 32",
    ),
    (", reference: true", "", "machines: none has `reference: true`"),
    (
        "listen: 127.0.0.1:7410",
        "listen: server-a:7410",
        "factory.listen: server-a is reachable from other computers",
    ),
    ("lease: 5m", "lease: 20s", "factory.lease: must be at least 3 heartbeats"),
    ("lease: 5m", "lease: five", "factory.lease: must be a duration such as 30s, 5m, 2h or 1d, not 'five'"),
    (
        "adapter: agent-text",
        "adapter: agent-txt",
        'providers.provider-b.adapter: unknown adapter "agent-txt"; did you mean "agent-text"?',
    ),
    (
        "machines: [machine-a, machine-b]",
        "machines: [machine-c]",
        'accounts.account-a.machines: unknown machine "machine-c"',
    ),
    ("extends: standard", "extends: careful", "flows.careful: careful -> careful is a circle"),
    (
        "extends: web-shop",
        "extends: date-library",
        "projects.date-library.extends: date-library -> date-library is a circle",
    ),
    (
        "request.review:",
        "request.revew:",
        'flows.careful: stages: unknown stage "request.revew"; did you mean "request.review"?',
    ),
    ("{reworks: 1}", "{rework: 1}", "flows.careful: limits: unknown key rework"),
    ("approve_batch: [owner]", "approve_batch: []", "people.approve_batch"),
    (
        "gates: {gate: library-fast, tests: library-fast, ",
        "gates: {gate: library-fast, ",
        "projects.puzzle-game.gates: flow careful runs tests; name a gate for each",
    ),
    (
        "evidence: game-scenes}",
        "evidence: game-scenes, lint: library-fast}",
        "projects.puzzle-game.gates.lint: flow careful never runs this job",
    ),
    (
        "paid: true}",
        "paid: true, hold: {gppu: [ask-owner]}}",
        'machines.machine-b.hold.gppu: unknown resource "gppu"; did you mean "gpu"?',
    ),
    (
        "paid: true}",
        "paid: true, hold: {gpu: ask-owner --gpu}}",
        "machines.machine-b.hold.gpu: must be a list of arguments",
    ),
    ("paid: true}", "paid: true, hold: [ask-owner]}", "machines.machine-b.hold: must be a mapping"),
    (
        "limits: {agents: 6}}",
        "limits: {agents: 6, week: 85%}}",
        "accounts.account-a.limits.week: adapter agent-events has no `quota_reading`, so nobody reads this window",
    ),
    (
        "evidence: game-scenes}",
        "evidence: game-scenes, after: publsh}",
        'projects.puzzle-game.gates.after: unknown gate "publsh"',
    ),
    (
        "guard: {protected_branches: [main]}",
        "guards: {}",
        'rules.guards: unknown module "guards"; did you mean "guard"?',
    ),
    (
        "guard: {protected_branches: [main]}",
        "guard: {protected: [main]}",
        "rules.guard: unknown guard setting(s): protected",
    ),
    (
        "  machine: {keep_free",
        "  machines: {keep_free",
        'defaults.machines: unknown section "machines"; did you mean "machine"?',
    ),
    ("  web-shop:", "  ../web-shop:", "projects.../web-shop: a name starts with a letter or digit"),
    (
        "ssh://git.example/puzzle-game.git",
        "--upload-pack=x",
        "projects.puzzle-game.repository: must not start with `-`",
    ),
    ('files: "captures/{variant}/*.png"', "files: captures/*.png", "gates.site-pages.files: needs {variant}"),
    (
        "timeout: 45m}",
        "timeout: 45m, unavailable: [0]}",
        "gates.site-full.unavailable: must be a list of exit codes from 1 up, such as [2, 75], not [0]",
    ),
    (
        "timeout: 45m}",
        "timeout: 45m, unavailable: [4294967296]}",
        "gates.site-full.unavailable: must be a list of exit codes from 1 up",
    ),
    ("timeout: 45m}", "timeout: 45m, ran: ../ran.txt}", "gates.site-full.ran: must be a path inside"),
    ("timeout: 45m}", "timeout: 45m, ran: 'C:\\ran.txt'}", "gates.site-full.ran: must be a path inside"),
    (
        "timeout: 45m}",
        "timeout: 45m, pool: {gpu-a: {}}}",
        "gates.site-full.unavailable: is required with `pool`",
    ),
    (
        "timeout: 45m}",
        "timeout: 45m, unavailable: [75], pool: {gpu-a: {start: [rent]}}}",
        'gates.site-full.pool.gpu-a.start: unknown key "start"',
    ),
    (
        "timeout: 45m}",
        "timeout: 45m, unavailable: [75], pool: {gpu-a: {slots: 0}}}",
        "gates.site-full.pool.gpu-a.slots: must be a whole number, 1 or more",
    ),
    ("version: 1", "version: 2", "version: must be 1"),
    ("version: 1\n", "version: 1\nx: &x [*x]\n", "not valid YAML: an alias (*name) is not accepted"),
    ("version: 1", "version: [", "not valid YAML"),
)


class ConfigurationTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)

    def load(self, text: str = THREE_PROJECTS) -> Configuration:
        return load(make_home(self.home, text)).configuration

    def problems(self, text: str) -> list[str]:
        with self.assertRaises(ConfigError) as caught:
            self.load(text)
        return str(caught.exception).splitlines()


class LoadTest(ConfigurationTest):
    def test_three_projects_of_different_kinds_share_one_file(self) -> None:
        configuration = self.load()
        self.assertEqual(list(configuration.projects), ["web-shop", "date-library", "puzzle-game"])
        self.assertEqual(configuration.factory.lease, 300)
        self.assertEqual(configuration.machines["machine-a"].capacity["memory"], 32 * 1024**3)
        self.assertEqual(configuration.machines["machine-b"].keep_free["disk"], 10 * 1024**3)
        self.assertEqual([step.name for step in configuration.gates["site-fast"].steps], ["types", "unit"])
        self.assertEqual(configuration.rules["guard"], {"protected_branches": ["main"]})

    def test_pool_keeps_its_order_and_gates_agree_about_the_slots(self) -> None:
        def with_pools(full: str, pages: str) -> str:
            text = THREE_PROJECTS.replace("timeout: 45m}", f"timeout: 45m, unavailable: [75], pool: {full}}}")
            files = 'files: "captures/{variant}/*.png"'
            return text.replace(files, f"{files}, unavailable: [75], pool: {pages}", 1)

        gates = self.load(with_pools("{gpu-b: {slots: 2, wait: 2m}, gpu-a: {}}", "{gpu-b: {slots: 2}}")).gates
        self.assertEqual(
            gates["site-full"].pool, (PoolMachine("gpu-b", 2, 120.0), PoolMachine("gpu-a", 1, 0.0))
        )
        self.assertEqual(gates["library-fast"].pool, ())
        problems = self.problems(with_pools("{gpu-b: {slots: 2}}", "{gpu-b: {slots: 1}}"))
        self.assertIn("pool.gpu-b.slots: another gate gives gpu-b", problems[0])

    def test_open_requests_are_as_many_as_the_agents_unless_written(self) -> None:
        for project in self.load().projects.values():
            self.assertEqual(project.open_requests, project.agents)
        text = THREE_PROJECTS.replace("limits: {agents: 10}", "limits: {agents: 7, open_requests: 3}")
        self.assertEqual(self.load(text).projects["web-shop"].open_requests, 3)

    def test_mappings_merge_and_lists_and_scalars_replace(self) -> None:
        library = self.load().projects["date-library"]
        self.assertEqual(
            dict(library.gates), {"gate": "library-fast", "tests": "site-full", "evidence": "site-pages"}
        )
        self.assertEqual((library.weight, library.agents, library.reviewers), (2, 4, ("code",)))
        self.assertEqual(library.repository, "ssh://git.example/date-library.git")

    def test_hold_names_a_program_per_resource(self) -> None:
        text = THREE_PROJECTS.replace(
            "paid: true}", "paid: true, hold: {gpu: [ask-owner, --gpu], all: [away]}}"
        )
        machines = self.load(text).machines
        self.assertEqual(machines["machine-b"].hold, {"gpu": ("ask-owner", "--gpu"), "all": ("away",)})
        self.assertEqual(machines["machine-a"].hold, {})

    def test_account_has_a_ceiling_for_each_window_its_adapter_reads(self) -> None:
        reading = "    silence: 20m\n    quota_reading: {command: [agent-cli, limits], windows: {week: {used: used}}}\n"
        text = THREE_PROJECTS.replace("    silence: 20m\n", reading)
        for written, expected in (("week: 85%", {"week": 85.0}), ("agents: 6", {})):
            limited = text.replace("machine-b], limits: {agents: 6}}", f"machine-b], limits: {{{written}}}}}")
            self.assertEqual(self.load(limited).accounts["account-a"].ceilings, expected)
        for written, problem in (("wek: 85%", 'did you mean "week"?'), ("week: 85", "such as 85%, not 85")):
            limited = text.replace("machine-b], limits: {agents: 6}}", f"machine-b], limits: {{{written}}}}}")
            self.assertIn(problem, self.problems(limited)[0])

    def test_copies_from_the_pool_are_chosen_per_project_and_judged_by_the_pool(self) -> None:
        def with_workspace(settings: str) -> str:
            return THREE_PROJECTS.replace("  web-shop:\n", f"  web-shop:\n    workspace: {settings}\n", 1)

        projects = self.load(with_workspace("{ready: 1}")).projects
        self.assertEqual(projects["web-shop"].workspace, {"ready": 1})
        self.assertIsNone(projects["puzzle-game"].workspace)
        problem, *_ = self.problems(with_workspace("{prepare: [[npm, ci]]}"))
        self.assertIn("key_files", problem)
        problem, *_ = self.problems(with_workspace("{base: main}"))
        self.assertIn("`base` is already a key of the project", problem)

    def test_project_with_several_repositories_is_written_once(self) -> None:
        split = """\
  shop:
    accounts: [account-a]
    limits: {agents: 2}
    gates: {gate: site-fast, tests: site-fast, evidence: site-pages}
    repositories:
      web: {repository: ssh://git.example/web.git}
      api: {repository: ssh://git.example/api.git, gates: {gate: library-fast}}
rules:
"""
        projects = self.load(THREE_PROJECTS.replace("rules:\n", split, 1)).projects
        self.assertNotIn("shop", projects)
        web, api = projects["shop-web"], projects["shop-api"]
        self.assertEqual((web.group, api.group, projects["web-shop"].group), ("shop", "shop", ""))
        self.assertEqual((web.repository, web.agents), ("ssh://git.example/web.git", 2))
        self.assertEqual((api.gates["gate"], api.gates["tests"]), ("library-fast", "site-fast"))
        self.assertEqual((web.accounts, api.accounts), (("account-a",), ("account-a",)))

    def test_defects_in_the_repositories_of_a_project_are_refused(self) -> None:
        for written, defect in (
            (
                "repositories: {}",
                "projects.web-shop.repositories: must be a mapping with a name for each one",
            ),
            (
                "repositories: {web: {}}",
                "projects.web-shop: has both `repository` and `repositories`; keep one",
            ),
        ):
            with self.subTest(written=written):
                found = self.problems(THREE_PROJECTS.replace("    weight: 2", f"    {written}", 1))
                self.assertIn(defect, "\n".join(found))

    def test_account_of_a_project_must_exist(self) -> None:
        found = self.problems(THREE_PROJECTS.replace("    weight: 2", "    accounts: [account-x]", 1))
        self.assertIn('projects.web-shop.accounts: unknown account "account-x"', "\n".join(found))

    def test_gate_after_the_merge_is_optional(self) -> None:
        text = THREE_PROJECTS.replace("evidence: game-scenes}", "evidence: game-scenes, after: library-fast}")
        projects = self.load(text).projects
        self.assertEqual(projects["puzzle-game"].gates["after"], "library-fast")
        self.assertNotIn("after", projects["web-shop"].gates)

    def test_image_reviewer_is_accepted_where_each_request_has_its_own_pictures(self) -> None:
        text = THREE_PROJECTS.replace("reviewers: [code, network]", "reviewers: [code, image]").replace(
            "evidence: site-pages}", "evidence: site-pages, preview: site-pages}"
        )
        projects = self.load(text).projects
        self.assertEqual(projects["web-shop"].reviewers, ("code", "image"))
        self.assertEqual(projects["web-shop"].gates["preview"], "site-pages")

    def test_factory_approves_its_own_batch_only_where_the_owner_writes_it(self) -> None:
        self.assertFalse(any(project.approves_itself for project in self.load().projects.values()))
        text = THREE_PROJECTS.replace("  web-shop:\n", "  web-shop:\n    automatic: {approve: true}\n", 1)
        projects = self.load(text).projects
        # A project that extends another one takes its setting too.
        allowed = [name for name, project in projects.items() if project.approves_itself]
        self.assertEqual(allowed, ["web-shop", "date-library"])
        wrong = "\n".join(self.problems(text.replace("{approve: true}", "{approve: yes-please}")))
        self.assertIn("projects.web-shop.automatic.approve: must be true or false", wrong)
        unknown = "\n".join(self.problems(text.replace("{approve: true}", "{retries: 2}")))
        self.assertIn("projects.web-shop.automatic.retries", unknown)

    def test_account_is_disabled_unless_a_person_enables_it(self) -> None:
        text = THREE_PROJECTS.replace("  account: {enabled: false, ", "  account: {")
        self.assertFalse(self.load(text).accounts["account-b"].enabled)

    def test_home_of_an_account_is_not_expanded_here(self) -> None:
        self.assertEqual(self.load().accounts["account-a"].home, "~/.agent-a")

    def test_flow_keeps_its_parent_and_lays_its_changes_over_it(self) -> None:
        flows = self.load().flows
        careful, standard = flows["careful"], flows["standard"]
        self.assertEqual((standard.limits.reworks, careful.limits.reworks), (2, 1))
        self.assertEqual(careful.subjects["request"].stages["review"].deadline, 7200)
        self.assertEqual(careful.limits.retry_first, standard.limits.retry_first)
        self.assertNotEqual(careful.hash, standard.hash)

    def test_flow_from_a_file_next_to_the_configuration(self) -> None:
        (self.home / "flow.yaml").write_text("version: 1\n")
        text = THREE_PROJECTS.replace("extends: standard", "file: flow.yaml")
        self.assertIn("flows.careful: ", self.problems(text)[0])
        missing = THREE_PROJECTS.replace("extends: standard", "file: other.yaml")
        self.assertIn("other.yaml cannot be read", self.problems(missing)[0])

    def test_warns_when_a_quota_or_a_disabled_account_will_stop_the_work(self) -> None:
        warnings = load(
            make_home(self.home, THREE_PROJECTS.replace("enabled: true", "enabled: false"))
        ).warnings
        self.assertIn(
            "accounts: none is enabled, so web-shop, date-library, puzzle-game will wait", warnings[1]
        )
        self.assertIn("providers.provider-b: has 1 account; its work stops when that quota ends", warnings[0])

    def test_warns_when_a_conversation_cannot_get_a_stronger_model(self) -> None:
        text = THREE_PROJECTS.replace(', "--model={model}", "--effort={effort}"]', "]")
        (warning,) = [item for item in load(make_home(self.home, text)).warnings if ".resume" in item]
        self.assertIn("adapters.agent-events.resume: does not name {model} and {effort}", warning)

    def test_file_with_a_broken_project_still_gives_the_address(self) -> None:
        path = make_home(self.home, THREE_PROJECTS.replace("flow: careful", "flow: none"))
        self.assertEqual(load_factory(path).port, 7410)


class RefusalTest(ConfigurationTest):
    def test_each_defect_names_line_path_and_fix(self) -> None:
        for before, after, message in REFUSALS:
            with self.subTest(after):
                self.assertIn(before, THREE_PROJECTS)
                text = THREE_PROJECTS.replace(before, after, 1)
                found = self.problems(text)
                matching = [line for line in found if message in line]
                self.assertTrue(matching, found)
                self.assertRegex(matching[0], r"^astronous\.yaml:\d+: ")

    def test_line_is_where_the_value_was_written_even_when_inherited(self) -> None:
        text = THREE_PROJECTS.replace("project: {flow: standard, ", "project: {flow: standart, ")
        line = 1 + text[: text.index("standart")].count("\n")
        found = self.problems(text)
        self.assertEqual(len([item for item in found if item.startswith(f"astronous.yaml:{line}: ")]), 2)

    def test_three_defects_give_three_messages_in_file_order(self) -> None:
        text = THREE_PROJECTS.replace("lease: 5m", "lease: 1s").replace("flow: careful", "flow: none")
        found = self.problems(text.replace("[npm, test]", "npm test"))
        self.assertEqual(
            [item.split(": ")[1] for item in found],
            ["factory.lease", "gates.site-fast.steps.unit", "projects.puzzle-game.flow"],
        )

    def test_secret_written_in_the_file_is_refused_without_repeating_it(self) -> None:
        value = "ghp" + "_" + "a1B2" * 10
        found = self.problems(THREE_PROJECTS.replace('AGENT_CLI_HOME: "{account_home}"', f"TOKEN: {value}"))
        self.assertEqual(
            found, ["astronous.yaml:19: looks like a secret; keep it in a file and write its path here"]
        )

    def test_secret_file_readable_by_others_is_refused(self) -> None:
        path = make_home(self.home, THREE_PROJECTS)
        let_everyone_read(self.home / "secrets" / "worker")
        (self.home / "secrets" / "operator").unlink()
        with self.assertRaises(ConfigError) as caught:
            load(path)
        message = str(caught.exception)
        self.assertIn("factory.secrets.worker: ", message)
        self.assertIn("run: icacls " if sys.platform == "win32" else "run: chmod 600", message)
        self.assertIn("`astronous init` creates it", message)

    def test_missing_secret_file_is_refused(self) -> None:
        path = make_home(self.home, THREE_PROJECTS)
        (self.home / "secrets" / "operator").unlink()
        with self.assertRaisesRegex(ConfigError, "factory.secrets.operator: .*`astronous init` creates it"):
            load(path)

    def test_module_settings_in_two_places_are_refused(self) -> None:
        (self.home / "config").mkdir()
        (self.home / "config" / "guard.yaml").write_text("{}")
        self.assertIn("rules.guard: config/guard.yaml exists too", self.problems(THREE_PROJECTS)[0])

    def test_text_that_is_not_a_configuration_gives_a_message_not_a_crash(self) -> None:
        for text in (
            "",
            "- a",
            "just text",
            "version: 1\nprojects: [a]",
            "version: 1\nfactory: 3",
            "a: \x00",
            "!!python/name:os.system x",
        ):
            with self.subTest(text):
                self.assertTrue(self.problems(text))
