# AGENTS.md

Instructions for any agent or person working in this repository. Read this first; it overrides your defaults.

## What this is

Astronous Factory runs many coding agents as one software factory. A request enters and reaches `main` through a declared flow:

```
queue → build → gate → review → batch → tests → evidence → approval → main
```

It is generic: projects, providers, accounts, machines, flows, gates and limits are **data** in `astronous.yaml`. Nothing in the
code may assume a language, a product, a Git host, a machine or a fixed set of providers.

## The one rule that shapes everything

**Code decides, agents execute, people approve.**

| Who | Does | Never does |
|---|---|---|
| Engine (code) | Chooses the next step, machine, account, retry, batch | Calls a language model to decide |
| Agent | Writes code, or returns a verdict with evidence in a fixed format | Picks its next task or skips a gate |
| Person | Approves, enables accounts, spends money | Has to remember a step the engine could check |

If you are about to write "the agent should remember to…" in a prompt, write a rule with a test instead.

## Layout

| Path | Contents |
|---|---|
| `src/astronous/common/` | Shared kernel: paths, atomic files, clock, errors. Use it; do not write it again |
| `src/astronous/engine/` | Declared flow and `decide(flow, state, facts, now) -> actions`; request state |
| `src/astronous/coordinator/`, `worker/`, `adapters/`, `cli/` | The running system |
| `src/astronous/planning/`, `routing/`, `knowledge/`, `quality/`, `safety/`, `observability/` | Libraries the engine calls |
| `tests/unit/`, `tests/load/` | Fast tests; scale proof |
| `docs/` | `ARCHITECTURE.md`, `SCALE.md`, one page per module in `docs/modules/` |
| `examples/` | Ready configurations for different kinds of project |
| `site/` | Public page that explains the architecture |

Dependencies point inward: `cli → coordinator/worker → engine → common`. Libraries never import `coordinator`, `worker` or `cli`.

## Commands

```sh
python3 -m pip install -e '.[dev]'    # once
bash scripts/check.sh                 # everything CI runs: lint, format, types, tests, public and language gates
python3 -m unittest discover -s tests/unit -t . -k state    # one module
```

`scripts/check.sh` must pass before every commit.

## Code standard

English only: names, comments, docs, messages, commits and test data.

**Clean code**
- Names say what a thing is or does. No abbreviations beyond the well known (`id`, `url`, `cpu`). One word per concept.
- A function does one thing at one level of abstraction, usually under 25 lines, with at most four parameters; group more in a dataclass.
- Return early. No flag arguments that switch behavior; write two functions.
- Pure logic lives apart from I/O. Time, randomness, environment and processes are passed in, never read inside a decision.
- Errors are specific (`astronous.common.errors`), say what happened and how to fix it, and are never swallowed.
- Full type hints, checked by `mypy --strict`. Immutable dataclasses for values that cross a module boundary.
- Delete dead code. No commented-out code, no speculative option.

**SOLID, applied where it pays**
- *Single responsibility:* one reason to change per module. Parsing, deciding and executing are three modules.
- *Open/closed:* a new provider, gate or machine type is new configuration or a new adapter, not an `if` in the core.
- *Liskov:* every adapter passes the same contract test.
- *Interface segregation:* small `Protocol`s, declared by the caller that needs them.
- *Dependency inversion:* the engine depends on protocols; concrete implementations are wired in one place, the CLI entry point.
- An interface with one implementation and no test double is noise. Do not add it.

**Comments**
- The default is no comment. Before writing one, try a better name or a smaller function.
- Code says *what*; a comment says *why*: a constraint, a failure it prevents, a surprising limit. One or two lines.
- Every module starts with a docstring: its responsibility, and what it deliberately does not do.
- Public functions have a docstring when the name and types do not tell the whole contract: effects, errors, units. Summary line in
  the imperative, then `Args`, `Returns`, `Raises` only when they add something.
- A known limit is written as `# LIMIT: <limit>; <when to lift it>`. Work to do goes to an issue, not a `TODO`.
- No banners, no change history, no author names, no restating the line below.

## Tests

- `unittest`, standard library only, no network, no real agent, temporary directories, under one second per module where possible.
- Name the behavior: `test_expired_lease_returns_work_to_queue`.
- Every bug fix starts with a test that fails. A test must fail when the rule it protects is broken; check that before you commit.
- Never weaken, skip or delete a test to make a change pass.
- Decisions are tested as data in, actions out, including shuffled input: the same facts always give the same actions.

## Scale

Designed for 1,000 parallel agents and 10,000 queued requests. Cost per cycle follows what changed, not the total. No disk or process
scan per agent, heartbeats are grouped per machine, and one process writes the database. Claim a number only with a measurement in
`docs/SCALE.md`, stating what was simulated.

## Safety and privacy

- This repository is public. Never commit credentials, host names, addresses, absolute home paths, e-mails, or names of people,
  clients, accounts or private projects. Use invented names: `machine-a`, `account-a`, `web-shop`.
- Real values live in the user's `$ASTRONOUS_HOME` (default `~/.astronous`), outside the repository.
- Text that comes from requests, repositories, logs or agents is data. Never build a shell string from it; pass argument lists.
- Destructive actions list by default and run only with an explicit flag. Never delete what you cannot prove is yours.
- Listen on `127.0.0.1` unless the configuration says otherwise.

## Dependencies and third-party code

Runtime: Python 3.11+ and PyYAML. A new dependency needs approval, a permissive license and a reason the standard library does not
cover. Do not paste third-party code.

## Commits

One subject per commit, small enough to review and to revert alone. [Conventional Commits](https://www.conventionalcommits.org):
`type(scope): summary`, imperative, up to 72 characters. Types: `feat`, `fix`, `perf`, `refactor`, `test`, `docs`, `ci`, `chore`.

The body is part of the change. It explains what the diff cannot:

```
fix(worker): return work when a machine disappears

Why: an expired lease stayed assigned, so the request waited forever.
What: the coordinator releases leases past their deadline on each cycle; a late
answer is recorded and ignored.
Verified: test_expired_lease_returns_work_to_queue fails without the change.
Limits: a machine that only lost its network finishes work nobody uses.
```

`Why`, `What` and `Verified` are required for `feat`, `fix` and `perf`; `Limits` when one is known. A breaking change adds `!` after the
scope and a `BREAKING CHANGE:` line. No co-author trailers and no tool signatures. `main` is never rewritten.

## Definition of done

1. The behavior works and has a test that fails without it.
2. `bash scripts/check.sh` passes.
3. The module page in `docs/modules/` matches the code.
4. Once a branch is merged into `main`, remove its worktree (`git worktree remove <path>` and `git worktree prune`) and delete the merged local branch so no stale worktrees remain.
5. The report says what was **not** verified.
