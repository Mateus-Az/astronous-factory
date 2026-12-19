"""The three commands, as functions that take their collaborators: `add`, `check` and `doctor`."""

import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path

from astronous.common.commands import shown, split_command
from astronous.common.errors import AstronousError
from astronous.interface.onboarding.check import Checked, plan, run_checks
from astronous.interface.onboarding.data import load_catalog
from astronous.interface.onboarding.detect import detect
from astronous.interface.onboarding.doctor import Check, run_doctor, summary
from astronous.interface.onboarding.errors import OnboardingError
from astronous.interface.onboarding.host import Host
from astronous.interface.onboarding.model import Catalog, Findings
from astronous.interface.onboarding.proposal import Answers, Proposal
from astronous.interface.onboarding.propose import Capacity, propose
from astronous.interface.onboarding.render import render_fragment
from astronous.interface.onboarding.runner import Runner
from astronous.interface.onboarding.scan import scan
from astronous.interface.onboarding.terminal import Terminal
from astronous.interface.onboarding.write import Machine, add_to_file

OK, REFUSED, UNANSWERED = 0, 1, 3
COMMAND_FLAGS = ("configure", "build", "lint", "test")
GIB = 1024**3


@dataclass(frozen=True)
class Options:
    path: Path
    answers: Answers
    config: Path
    stacks: Path | None = None
    yes: bool = False
    as_json: bool = False
    allow_run: bool = False
    timeout: float = 300.0


def parse_commands(values: Mapping[str, str | None]) -> dict[str, tuple[str, ...]]:
    """Turn the text of `--build`, `--lint`, `--test` into argument lists. No shell reads them.

    Raises:
        OnboardingError: A command is empty or has an unclosed quote.
    """
    commands = {}
    for kind, text in values.items():
        if text is None:
            continue
        try:
            argv = tuple(split_command(text))
        except ValueError as error:
            raise OnboardingError(f"--{kind} {text!r} cannot be split into arguments: {error}") from error
        if not argv:
            raise OnboardingError(f"--{kind} is empty; give the command to run")
        commands[kind] = argv
    return commands


def _read(options: Options, target: str = "posix") -> tuple[Catalog, Findings]:
    catalog = load_catalog(options.stacks)
    facts = scan(options.path, catalog.signals.ignore_dirs, catalog.readable_patterns())
    return catalog, detect(facts, catalog, target)


def _machine(host: Host) -> Machine:
    memory = host.memory_bytes()
    gigabytes = max(1, int(memory * 0.75) // GIB) if memory else 4
    return Machine(host.cpu_count(), gigabytes)


def _ask_missing(
    proposal: Proposal, findings: Findings, options: Options, terminal: Terminal, capacity: Capacity | None
) -> Proposal:
    answers = options.answers
    for question in proposal.questions:
        reply = terminal.ask(f"{question.text}\n  ({question.flag})")
        if reply is None:
            continue
        if question.key == "repository":
            answers = Answers(answers.name, reply, answers.base, answers.commands)
        else:
            commands = {**(answers.commands or {}), question.key: tuple(split_command(reply))}
            answers = Answers(answers.name, answers.repository, answers.base, commands)
    return propose(findings, answers, capacity) if answers != options.answers else proposal


def add(options: Options, host: Host, terminal: Terminal) -> int:
    """Read the project, show the proposal, ask what is missing, and write only after a yes."""
    _, findings = _read(options, host.platform().name)
    exists = options.config.exists()
    capacity = None if exists else _capacity(_machine(host))
    proposal = propose(findings, options.answers, capacity)
    if proposal.questions and terminal.interactive and not options.yes:
        proposal = _ask_missing(proposal, findings, options, terminal, capacity)
    return _finish_add(options, proposal, host, terminal)


def _capacity(machine: Machine) -> Capacity:
    return Capacity(machine.cpu, machine.memory_gb)


def _finish_add(options: Options, proposal: Proposal, host: Host, terminal: Terminal) -> int:
    fragment = render_fragment(proposal)
    if options.as_json:
        return _add_json(options, proposal, fragment, host, terminal)
    terminal.say(fragment)
    for question in proposal.questions:
        terminal.say(f"Missing: {question.text}\n  answer with {question.flag} ...")
    if proposal.questions:
        terminal.warn("Nothing was written: answer what is missing, then run the same command again.")
        return UNANSWERED
    if not (options.yes or (terminal.interactive and terminal.confirm(f"Write this to {options.config}?"))):
        terminal.say(f"Nothing was written. Run the same command with --yes to add it to {options.config}.")
        return OK
    written = add_to_file(options.config, proposal, _machine(host))
    terminal.say(f"Written: {written.path}" + (" (new file)" if written.created else ""))
    terminal.say(f"Next: astronous validate, then astronous check {options.path}")
    return OK


def _add_json(options: Options, proposal: Proposal, fragment: str, host: Host, terminal: Terminal) -> int:
    written = None
    if proposal.complete and options.yes:
        written = str(add_to_file(options.config, proposal, _machine(host)).path)
    document = {
        "project": proposal.project,
        "proposal": fragment,
        "questions": [asdict(q) for q in proposal.questions],
        "written": written,
    }
    print(json.dumps(document), file=terminal.out)
    return OK if proposal.complete else UNANSWERED


def check(
    options: Options,
    runner: Runner,
    terminal: Terminal,
    environ: Mapping[str, str],
    target: str = "posix",
) -> int:
    """Show what would run; run it in a temporary copy only with permission."""
    catalog, findings = _read(options, target)
    planned = plan(findings, options.answers.commands)
    if not planned:
        terminal.warn("No command was found to check. Name one with --test 'COMMAND'.")
        return REFUSED
    for item in planned:
        terminal.say(f"{item.command.kind:9} {item.where}: {shown(item.command.argv)}")
    if not (
        options.allow_run or (terminal.interactive and terminal.confirm("Run these in a temporary copy?"))
    ):
        terminal.say(
            "Nothing ran. Run the same command with --allow-run to try them in a temporary copy of the project."
        )
        return OK
    results = run_checks(
        planned,
        options.path,
        catalog.signals.ignore_dirs,
        runner,
        environ,
        options.timeout,
        lambda c: _report(terminal, c),
    )
    failed = [checked for checked in results if checked.result.outcome != "passed"]
    terminal.say(f"{len(results) - len(failed)} passed, {len(failed)} did not")
    return REFUSED if failed else OK


def _report(terminal: Terminal, checked: Checked) -> None:
    result = checked.result
    line = f"{result.outcome:8} {checked.planned.command.kind} ({result.seconds:.1f} s)"
    terminal.say(line)
    if result.outcome != "passed" and result.tail:
        terminal.say("\n".join("    " + text for text in result.tail.splitlines()[-12:]))


def doctor(
    home: Path, config: Path, host: Host, terminal: Terminal, as_json: bool, known_programs: tuple[str, ...]
) -> int:
    checks = run_doctor(host, home, config, known_programs)
    if as_json:
        print(
            json.dumps({"summary": summary(checks), "checks": [asdict(c) for c in checks]}), file=terminal.out
        )
    else:
        for item in checks:
            _print_check(terminal, item)
        counts = summary(checks)
        terminal.say(f"{counts['ok']} ok, {counts['warn']} to look at, {counts['fail']} to fix")
    return REFUSED if any(item.status == "fail" for item in checks) else OK


def _print_check(terminal: Terminal, item: Check) -> None:
    terminal.say(f"{item.status.upper():4} {item.name}: {item.detail}")
    if item.fix:
        terminal.say(f"       fix: {item.fix}")


def known_programs(stacks: Path | None) -> tuple[str, ...]:
    try:
        return load_catalog(stacks).agent_programs
    except AstronousError:
        return ()
