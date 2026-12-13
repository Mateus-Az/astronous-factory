# Astronous Factory

[![ci](https://github.com/Mateus-Az/astronous-factory/actions/workflows/ci.yml/badge.svg)](https://github.com/Mateus-Az/astronous-factory/actions/workflows/ci.yml)

A software factory for many coding agents. It is generic, configured with data, and deterministic:

```
queue → build → gate → review → batch → tests → evidence → approval → main
```

**Code decides, agents execute, people approve.** No language model chooses what happens next. An agent writes code or returns a
verdict with evidence; which step, machine, account and retry comes next is a rule with a test.

> **Status: under construction.** Each module has its own tests. The end-to-end path and the scale target (1,000 parallel agents) are
> still being proven, and the results will be in `docs/SCALE.md`.

## Start

```sh
python3 -m pip install -e '.[dev]'
bash scripts/check.sh
```

Requires Python 3.11 or newer.

## Read next

- [Modules](docs/MODULES.md): the pieces and what each one does
- [AGENTS.md](AGENTS.md): architecture rules, code standard, tests and commits
