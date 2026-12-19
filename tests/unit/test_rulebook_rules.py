"""Behavior of the pure half of the rulebook: reading a file, choosing for a request, and writing what an agent gets."""

import os
import random
import time
import unittest
from pathlib import Path
from typing import Any

from astronous.knowledge.rulebook import Book, Request, Rule, RulebookError, Skill, render, select
from astronous.knowledge.rulebook.document import read_document, set_fields
from astronous.knowledge.rulebook.globs import check_pattern, covers, matches, overlaps
from astronous.knowledge.rulebook.model import Check, Problem, Scope
from astronous.knowledge.rulebook.parse import parse_rule, parse_skill
from astronous.knowledge.rulebook.precedence import find_conflicts
from astronous.knowledge.rulebook.select import governing
from astronous.knowledge.rulebook.suggest import Suggestion, suggest

COMMAND = ("python", "-m", "rulebook")


def rule(name: str, text: str = "", state: str = "active", topic: str = "", **scope: Any) -> Rule:
    return Rule(name, text or f"Text of {name}.", Scope(**scope), state, topic)


def names(book: Book, **request: Any) -> list[str]:
    return [one.item.name for one in select(book, Request(**request)).chosen]


def problems_of(text: str | bytes, name: str = "sample") -> list[Problem]:
    try:
        parse_rule(name, text.encode() if isinstance(text, str) else text)
    except RulebookError as error:
        return list(error.problems)
    return []


class ReadingARuleTest(unittest.TestCase):
    def test_text_alone_is_a_rule_for_everybody_that_is_in_use(self) -> None:
        read = parse_rule("sample", b"Say why.\n")
        self.assertEqual(
            ("Say why.", Scope(), "active", None), (read.text, read.scope, read.state, read.check)
        )

    def test_every_field_is_read_and_one_value_needs_no_list(self) -> None:
        read = parse_rule(
            "sample",
            b"---\nproject: web-shop\nrole: [builder, code]\npath: src/**\nstage: build\nprovider: provider-a\n"
            b"topic: Colors\nstate: off\n---\nUse tokens.",
        )
        scope = Scope(("web-shop",), ("builder", "code"), ("build",), ("src/**",), ("provider-a",))
        self.assertEqual((scope, "Colors", "off"), (read.scope, read.topic, read.state))

    def test_state_on_and_off_survive_yaml_which_reads_them_as_true_and_false(self) -> None:
        for written, state in (("on", "active"), ("off", "off"), ("active", "active"), ("draft", "draft")):
            with self.subTest(written=written):
                self.assertEqual(state, parse_rule("sample", f"---\nstate: {written}\n---\nx".encode()).state)

    def test_a_rule_that_blocks_waits_as_a_draft_unless_the_file_says_otherwise(self) -> None:
        self.assertEqual("draft", parse_rule("sample", b"---\nforbid: x\n---\ny").state)
        self.assertEqual("active", parse_rule("sample", b"---\nforbid: x\nstate: active\n---\ny").state)

    def test_each_check_is_read(self) -> None:
        for written, expected in (
            (r"forbid: console\.log", Check("forbid", (r"console\.log",))),
            ("require: License", Check("require", ("License",))),
            ("forbid_path: migrations/**", Check("forbid_path", ("migrations/**",))),
            ("max_size: 400 lines", Check("max_size", ("400", "lines"))),
            ("max_size: 2 KB", Check("max_size", ("2048", "bytes"))),
            ("command: [npm, test]\ntimeout: 30", Check("command", ("npm", "test"), 30.0)),
        ):
            with self.subTest(written=written):
                self.assertEqual(expected, parse_rule("sample", f"---\n{written}\n---\nx".encode()).check)

    def test_a_bad_file_is_reported_with_file_and_line(self) -> None:
        for text, line, words in (
            ("---\nproject: web-shop\nroll: builder\n---\nx", 3, "did you mean `role`"),
            ("---\nstate: maybe\n---\nx", 2, "draft, active, off"),
            ("---\nproject: web-shop\nproject: other\n---\nx", 3, "written twice"),
            ("---\nproject: web-shop\n", 1, "no closing"),
            ("---\nproject: web-shop\n---\n", 1, "no text"),
            ("---\nproject: [a\nrole: b\n---\nx", 3, "not valid YAML"),
            ("---\n- a\n---\nx", 2, "must be lines like"),
            ("---\nproject: yes\n---\nx", 2, "quotes"),
            ("---\nproject: web shop\n---\nx", 2, "valid name"),
            ("---\nforbid: '('\n---\nx", 2, "not a regular expression"),
            ("---\nforbid: 'a*'\n---\nx", 2, "empty line"),
            ("---\nforbid: 'a{99999999999}'\n---\nx", 2, "not a regular expression"),
            (f"---\nforbid: {'a' * 501}\n---\nx", 2, "longer than"),
            ("---\nforbid: a\nrequire: b\n---\nx", 3, "one check"),
            ("---\nmax_size: big\n---\nx", 2, "400 lines"),
            ("---\ncommand: npm test\n---\nx", 2, "is a list"),
            ("---\ncommand: [npm]\ntimeout: 99999\n---\nx", 3, "seconds"),
            ("---\ncommand: [npm]\ntimeout: .nan\n---\nx", 3, "seconds"),
            ("---\nforbid: a\ntimeout: 3\n---\nx", 3, "only for a rule with `command`"),
            ("---\nguard: off\n---\nx", 2, "unknown field"),
            ("first\nsecond ‮ hidden", 2, "invisible"),
            (b"first\n\xff", 2, "not UTF-8"),
            (f"---\n{'[' * 3000}\n---\nx", 1, "the front matter"),
        ):
            with self.subTest(text=str(text)[:40]):
                found = problems_of(text)
                self.assertEqual(1, len(found), found)
                self.assertIn(words, found[0].message)
                if "[[[" not in str(text):
                    self.assertEqual(f"rules/sample.md:{line}", found[0].place)

    def test_every_problem_of_a_file_is_reported_at_once(self) -> None:
        found = problems_of("---\nroll: x\nstate: maybe\npath: ../x\n---\ny")
        self.assertEqual([2, 4, 3], [int(one.place.split(":")[1]) for one in found])

    def test_windows_line_ends_and_byte_order_mark_are_accepted(self) -> None:
        read = parse_rule("sample", b"\xef\xbb\xbf---\r\nproject: a\r\n---\r\nOne.\r\nTwo.\r\n")
        self.assertEqual(("One.\nTwo.", ("a",)), (read.text, read.scope.project))

    def test_a_skill_needs_name_description_and_instructions(self) -> None:
        with self.assertRaises(RulebookError) as caught:
            parse_skill("tidy", b"---\nname: other\n---\n", {}, ())
        text = str(caught.exception)
        for words in ("`description` is missing", "use the same", "no instructions"):
            self.assertIn(words, text)

    def test_a_skill_made_for_another_tool_keeps_its_fields_but_not_a_misspelled_scope(self) -> None:
        head = b"---\nname: tidy\ndescription: Tidy up.\n"
        self.assertEqual("Tidy up.", parse_skill("tidy", head + b"license: MIT\n---\nx", {}, ()).description)
        with self.assertRaisesRegex(RulebookError, "did you mean `project`"):
            parse_skill("tidy", head + b"projct: a\n---\nx", {}, ())


class ChangingAFieldTest(unittest.TestCase):
    def test_comments_order_and_text_stay_as_written(self) -> None:
        text = "---\n# mine\nproject: a # shop\npath:\n  - src/**\n  - lib/**\n# next\nrole: b\n---\nBody.\n\n- x\n"
        changed = set_fields(text, {"path": "docs", "state": "off", "role": None})
        expected = "---\n# mine\nproject: a # shop\npath: docs\n# next\nstate: off\n---\nBody.\n\n- x\n"
        self.assertEqual(expected, changed)

    def test_a_text_without_fields_gains_and_loses_its_front_matter(self) -> None:
        with_state = set_fields("Body.\n", {"state": "off"})
        self.assertEqual("---\nstate: off\n---\nBody.\n", with_state)
        self.assertEqual("Body.\n", set_fields(with_state, {"state": None}))

    def test_any_value_reads_back_as_it_was_given(self) -> None:
        for value in (r"\bx\.y\b", "# a: b", "'quoted' \"both\"", "{x}", "no", "2", "*", ["a, b", "- c"]):
            with self.subTest(value=value):
                written = set_fields("Body.", {"forbid": value})
                self.assertEqual(value, read_document(written).fields["forbid"])


class PathPatternTest(unittest.TestCase):
    def test_a_pattern_that_could_leave_the_project_is_refused(self) -> None:
        for pattern in (
            "/etc/passwd",
            "~/x",
            "../x",
            "src/../../x",
            "src/..",
            "a\\b",
            "",
            "a//b",
            "./",
            "a\nb",
        ):
            with self.subTest(pattern=pattern):
                self.assertTrue(check_pattern(pattern))
        self.assertIn("src/**/*.ts", check_pattern("src/**.ts"))
        self.assertTrue(check_pattern("**/a/**/b/**/c/**"))

    def test_stars_stop_at_folders_and_double_stars_do_not(self) -> None:
        for pattern, path, expected in (
            ("src/*.ts", "src/a.ts", True),
            ("src/*.ts", "src/ui/a.ts", False),
            ("src/**/*.ts", "src/a.ts", True),
            ("src/**/*.ts", "src/ui/deep/a.ts", True),
            ("src/**", "src/a", True),
            ("src/**", "srcs/a", False),
            ("**/*.css", "a.css", True),
            ("src", "src/ui/a.ts", True),
            ("src/", "src/ui/a.ts", True),
            ("./src", "src/ui/a.ts", True),
            ("src/ui/a.ts", "src/ui/a.ts", True),
            ("src/ui/a.ts", "src/ui/a.tsx", False),
            ("app/[id]/page.ts", "app/[id]/page.ts", True),
            ("app/[id]/page.ts", "app/i/page.ts", False),
            ("a?c", "abc", True),
            ("a?c", "a/c", False),
            ("**", "anything/at/all", True),
            ("src/ui/**", str(Path("src/ui/form.ts")), True),
            # On POSIX this is one file with an odd name, at the top of the project.
            ("src/ui/**", r"src\ui\form.ts", os.sep == "\\"),
        ):
            with self.subTest(pattern=pattern, path=path):
                self.assertEqual(expected, matches(pattern, path))

    def test_a_pattern_meets_the_area_of_a_task(self) -> None:
        for pattern, area, meets, whole in (
            ("src/ui/**", "src/ui/form.ts", True, True),
            ("src/ui/**", str(Path("src/ui/form.ts")), True, True),
            ("src/ui/**", str(Path("src/ui/**")), True, True),
            ("src/ui/*.css", "src/ui/**", True, False),
            ("src/ui/**", "src/ui/forms", True, True),
            ("src/ui/**", "src/**", True, False),
            ("**/*.css", "src/ui", True, False),
            ("src/*", "src/ui", True, False),
            ("tests/**", "src/**", False, False),
            ("src/a*z.ts", "src/*b*.ts", True, False),
            ("src/*.ts", "src/*.css", False, False),
        ):
            with self.subTest(pattern=pattern, area=area):
                self.assertEqual((meets, whole), (overlaps(pattern, area), covers(pattern, area)))

    def test_hostile_patterns_take_bounded_time(self) -> None:
        started = time.perf_counter()
        matches("/".join(["a*a*a*a*a*a*a*a*a*a*b"] * 3), "/".join(["a" * 200] * 3))
        overlaps("*a" * 100, "*b" * 100)
        matches("**/x/**/x/**/y", "x/" * 100)
        self.assertLess(time.perf_counter() - started, 1.0)


class ChoosingTest(unittest.TestCase):
    def test_a_rule_chosen_by_path_is_delivered_however_the_system_spells_it(self) -> None:
        book = Book((rule("ui", path=("src/ui/**",)), rule("docs", path=("docs/**",))))
        self.assertEqual(["ui"], names(book, paths=("src/ui/form.ts",)))
        self.assertEqual(["ui"], names(book, paths=(str(Path("src/ui/form.ts")),)))

    def test_each_field_of_a_scope_filters_and_its_absence_does_not(self) -> None:
        book = Book(
            (
                rule("everyone"),
                rule("project", project=("web-shop",)),
                rule("role", role=("builder",)),
                rule("stage", stage=("build",)),
                rule("path", path=("src/**",)),
                rule("provider", provider=("provider-a",)),
            )
        )
        work = {"project": "web-shop", "role": "builder", "stage": "build", "paths": ("src/a.ts",)}
        self.assertEqual(6, len(names(book, **work, provider="provider-a")))
        for field, other in (
            ("project", "docs"),
            ("role", "code"),
            ("stage", "gate"),
            ("provider", "provider-b"),
            ("paths", ("docs/a.md",)),
        ):
            with self.subTest(field=field):
                request = {**work, "provider": "provider-a", field: other}
                self.assertNotIn(field.removesuffix("s"), names(book, **request))
                self.assertEqual(5, len(names(book, **request)))

    def test_a_field_nobody_gave_keeps_the_rule_and_says_so(self) -> None:
        chosen = select(Book((rule("one", role=("builder",)),)), Request()).chosen
        self.assertIn("role builder (not given, so it stays)", chosen[0].reason)

    def test_only_active_rules_are_given_and_the_others_say_why(self) -> None:
        book = Book((rule("a", state="draft"), rule("b", state="off"), rule("c", role=("code",))))
        selection = select(book, Request(role="builder"))
        self.assertEqual((), selection.chosen)
        self.assertEqual(
            {"a": "draft; `on a` turns it on", "b": "off; `on b` turns it on", "c": "only for role code"},
            {one.item.name: one.reason for one in selection.left_out},
        )

    def test_the_more_specific_rule_of_a_topic_replaces_the_general_one_and_it_is_told(self) -> None:
        book = Book(
            (
                rule("general", topic="Style"),
                rule("shop", topic="style", project=("web-shop",)),
                rule("shop-ui", topic="style", project=("web-shop",), path=("src/ui/**",)),
                rule("shop-forms", topic="style", project=("web-shop",), path=("src/ui/forms/**",)),
                rule("unrelated"),
            )
        )
        self.assertEqual(
            ["shop-forms", "unrelated"], names(book, project="web-shop", paths=("src/ui/forms/a.ts",))
        )
        self.assertEqual(["shop-ui", "unrelated"], names(book, project="web-shop", paths=("src/ui/a.ts",)))
        self.assertEqual(["shop", "unrelated"], names(book, project="web-shop", paths=("docs/a.md",)))
        self.assertEqual(["general", "unrelated"], names(book, project="docs", paths=("docs/a.md",)))
        left_out = select(book, Request("web-shop", paths=("docs/a.md",))).left_out
        self.assertIn("rules/shop says something more specific", left_out[0].reason)

    def test_a_rule_for_a_part_of_the_work_does_not_hide_the_general_one(self) -> None:
        book = Book((rule("general", topic="size"), rule("tests", topic="size", path=("tests/**",))))
        self.assertEqual(["tests", "general"], names(book, paths=("tests/a.py", "src/a.py")))
        self.assertEqual(["tests", "general"], names(book))

    def test_a_rule_of_the_project_never_replaces_one_of_the_person(self) -> None:
        mine = rule("mine", topic="style")
        theirs = Rule("theirs", "x", Scope(project=("web-shop",)), topic="style", origin="web-shop")
        self.assertEqual(["mine"], names(Book((theirs, mine)), project="web-shop"))

    def test_the_answer_does_not_depend_on_the_order_of_the_rules(self) -> None:
        rules = [
            rule(f"r{n}", topic=f"t{n % 7}", project=("a", "b")[: n % 3], role=("x",) * (n % 2))
            for n in range(40)
        ]
        expected = names(Book(tuple(rules)), project="a", role="x")
        for seed in range(5):
            random.Random(seed).shuffle(rules)
            self.assertEqual(expected, names(Book(tuple(rules)), project="a", role="x"))

    def test_one_file_is_governed_by_the_deepest_matching_path(self) -> None:
        rules = [
            rule("all", topic="t", path=("src/**",)),
            rule("deep", topic="t", path=("docs/**", "src/ui/**")),
        ]
        self.assertEqual(["deep"], [one.name for one in governing(rules, Request(), "src/ui/a.ts")])
        self.assertEqual(["all"], [one.name for one in governing(rules, Request(), "src/a.ts")])


class ConflictTest(unittest.TestCase):
    def conflict(self, one: Rule, other: Rule) -> bool:
        found = bool(find_conflicts([one], [one, other]))
        self.assertEqual(found, bool(find_conflicts([other], [one, other])))
        return found

    def test_equal_scopes_on_one_subject_conflict(self) -> None:
        self.assertTrue(self.conflict(rule("a", topic="t"), rule("b", topic="T")))
        self.assertTrue(self.conflict(rule("a", "Same  text."), rule("b", "same text.")))
        self.assertTrue(
            self.conflict(rule("a", topic="t", project=("x",)), rule("b", topic="t", role=("builder",)))
        )
        self.assertTrue(
            self.conflict(rule("a", topic="t", path=("src/*.ts",)), rule("b", topic="t", path=("src/a.*",)))
        )

    def test_no_conflict_when_scope_subject_or_state_separates_them(self) -> None:
        for one, other in (
            (rule("a", topic="t"), rule("b", topic="u")),
            (rule("a", topic="t"), rule("b", topic="t", project=("x",))),
            (rule("a", topic="t", project=("x",)), rule("b", topic="t", project=("y",))),
            (rule("a", topic="t", path=("src/**",)), rule("b", topic="t", path=("src/ui/**",))),
            (rule("a", topic="t", path=("src/**",)), rule("b", topic="t", path=("docs/**",))),
            (rule("a", topic="t"), rule("b", topic="t", state="off")),
        ):
            with self.subTest(one=one.scope, other=other.scope, state=other.state):
                self.assertFalse(self.conflict(one, other))

    def test_two_size_limits_need_different_scopes(self) -> None:
        small = Rule("small", "x", check=Check("max_size", ("100", "lines")))
        large = Rule("large", "y", check=Check("max_size", ("900", "lines")))
        bytes_ = Rule("bytes", "z", check=Check("max_size", ("900", "bytes")))
        self.assertTrue(self.conflict(small, large))
        self.assertFalse(self.conflict(small, bytes_))

    def test_without_a_conflict_no_file_is_governed_by_two_rules_of_one_topic(self) -> None:
        draw = random.Random(7)
        patterns = ("src/**", "src/ui/**", "src/*.ts", "**/*.ts", "src/ui/a.ts", "docs")
        for _ in range(400):
            pair = [
                rule(
                    name,
                    topic="t",
                    project=draw.choice(((), ("x",), ("x", "y"))),
                    path=tuple(draw.sample(patterns, draw.randint(0, 2))),
                )
                for name in ("a", "b")
            ]
            if find_conflicts(pair, pair):
                continue
            for path in ("src/a.ts", "src/ui/a.ts", "docs/a.ts", "a.ts"):
                self.assertLessEqual(len(governing(pair, Request(project="x"), path)), 1, pair)


class RenderingTest(unittest.TestCase):
    def text(self, book: Book, limit: int = 6000, **request: Any) -> str:
        return render(select(book, Request(**request)), book, limit, COMMAND).text

    def test_checked_rules_come_first_and_files_are_named(self) -> None:
        checked = Rule("b", "Never x.", Scope(path=("src/**",)), check=Check("forbid", ("x",)))
        text = self.text(Book((rule("a", "One.\nTwo."), checked)))
        self.assertIn("- [checked] Never x. (files: src/**)\n- One.\n  Two.\n", text)

    def test_nothing_chosen_gives_no_text(self) -> None:
        self.assertEqual("", self.text(Book()))

    def test_a_skill_shows_how_to_read_it_and_its_scripts_only_when_allowed(self) -> None:
        skill = Skill("tidy", "Tidy up.", files={"run.sh": "0" * 64}, scripts=("run.sh",))
        before = self.text(Book(skills=(skill,)))
        self.assertIn("- tidy: Tidy up. Read it: python -m rulebook read tidy", before)
        self.assertNotIn("rulebook run", before)
        after = self.text(Book(skills=(skill,), allowed={skill.key: skill.permission}))
        self.assertIn("run.sh. Run one: python -m rulebook run tidy SCRIPT", after)

    def test_the_size_limit_holds_and_what_was_left_out_is_named(self) -> None:
        draw = random.Random(3)
        for _ in range(200):
            rules = tuple(rule(f"rule-{n}", "é" * draw.randint(1, 400)) for n in range(draw.randint(1, 60)))
            skills = tuple(Skill(f"skill-{n}", "d" * draw.randint(1, 200)) for n in range(draw.randint(0, 5)))
            book, limit = Book(rules, skills), draw.randint(500, 6000)
            done = render(select(book, Request()), book, limit, COMMAND)
            self.assertLessEqual(len(done.text.encode()), limit)
            self.assertEqual(len(done.text.encode()), done.size)
            self.assertEqual(len(rules) + len(skills), len(done.items))
            self.assertEqual(bool(done.omitted), "Left out for size:" in done.text)

    def test_a_large_rule_does_not_push_out_the_small_ones_after_it(self) -> None:
        book = Book((rule("a", "x" * 5000), rule("b", "Short.")))
        done = render(select(book, Request()), book, 1000, COMMAND)
        self.assertIn("Short.", done.text)
        self.assertIn("Left out for size: a\n", done.text)


class SuggestionTest(unittest.TestCase):
    def test_the_check_hidden_in_a_sentence_is_found(self) -> None:
        for text, expected in (
            ("Never leave `console.log` in the code.", Suggestion("forbid", r"\bconsole\.log\b")),
            ("Do not use `var `.", Suggestion("forbid", r"\bvar ")),
            ("Never edit `db/migrations/**`.", Suggestion("forbid_path", "db/migrations/**")),
            ("Keep files under 400 lines.", Suggestion("max_size", "400 lines")),
            ("`npm run lint` must pass.", Suggestion("command", "npm run lint")),
            ("Every file starts with `SPDX-License`.", Suggestion("require", r"\bSPDX\-License\b")),
            ("Write clear names.", None),
            ("Prefer `const`.", None),
        ):
            with self.subTest(text=text):
                self.assertEqual(expected, suggest(text))

    def test_a_long_text_made_to_be_slow_is_read_quickly(self) -> None:
        started = time.perf_counter()
        suggest("no edit " * 2000)
        self.assertLess(time.perf_counter() - started, 0.5)


if __name__ == "__main__":
    unittest.main()
