<p align="center">
  <img src="docs/assets/banner.jpg" alt="Astronous Factory. Code decides. Agents execute. People approve." width="100%">
</p>

<p align="center">
  <a href="https://github.com/Mateus-Az/astronous-factory/actions/workflows/ci.yml"><img src="https://github.com/Mateus-Az/astronous-factory/actions/workflows/ci.yml/badge.svg" alt="Continuous integration"></a>
  <img src="https://img.shields.io/badge/python-3.11%2B-0b1618" alt="Python 3.11 or newer">
  <img src="https://img.shields.io/badge/types-mypy%20strict-0b1618" alt="Types checked with mypy strict">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache%202.0-0b1618" alt="Apache License 2.0"></a>
  <img src="https://img.shields.io/badge/status-under%20construction-ffa24d" alt="Status: under construction">
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="docs/GETTING_STARTED.md">First request</a> ·
  <a href="docs/ARCHITECTURE.md">Architecture</a> ·
  <a href="docs/CONFIGURATION.md">Configuration</a> ·
  <a href="docs/MODULES.md">Modules</a> ·
  <a href="docs/DECISIONS.md">Decisions</a>
</p>

Astronous Factory turns many coding agents into one production line. You send a request. It is built, checked, reviewed, tested in a
batch and shown to you with evidence. Nothing reaches `main` until a person approves that exact commit.

No language model chooses what happens next. The next step, the machine, the account and the retry come from a table of rules, and
**the same facts always give the same decision**.

## See it decide

`astronous simulate` runs the real rules on a pretend request. No agent starts. Every line names the rule and the fact behind it:

```text
$ astronous simulate my-project --requests 1

00:00:00  request/r-1  R6   start_agent builder -> build on machine-a/account-a/model-large  (plan.status is accepted; …)
00:40:00  request/r-1  R7   -> gate                       (delivery.status is delivered)
00:45:00  request/r-1  R15  -> review                     (gate.result is passed)
00:55:00  request/r-1  R20  -> batch                      (review.result is approve)
00:57:00  batch/b-1    B4   -> tests                      (assembly.result is passed)
01:02:00  batch/b-1    B7   -> evidence                   (tests.result is passed)
01:07:00  batch/b-1    B18  ask_person approve_batch      (approval.answer is absent)
01:27:00  batch/b-1    B19  merge base                    (approval.answer is approve; base.current is True)
01:28:00  request/r-1  R2   -> main                       (git.merged is True)
```

<sub>Shortened: the full run has 18 decisions. Times are assumed by the simulation, not a forecast.</sub>

When something waits, it says why: `no account takes work (account-a: a person has not enabled it)`.

## Why

One agent is easy to follow. With dozens, an agent skips a step, two of them edit the same file, one account runs out while another
sits idle, and nobody knows why a request stopped. Asking a model to coordinate the others adds one more thing that can forget.

| Who | Does | Never does |
|---|---|---|
| **Code** | Chooses the next step, machine, account, retry and batch | Calls a language model to decide |
| **Agent** | Writes code, or returns a verdict with evidence in a fixed format | Picks its next task or skips a gate |
| **Person** | Approves, answers questions, enables accounts, spends money | Has to remember a step the code could check |

## How a request travels

```mermaid
flowchart LR
    backlog -.-> queue --> build --> gate --> review --> batch --> tests --> evidence --> approval --> main
    gate & review -. failed .-> rework
    tests & evidence -. "only the culprit" .-> rework
    rework -.-> queue

    classDef code fill:#0b1618,stroke:#6fdcf0,color:#eef5f6
    classDef agent fill:#0b1618,stroke:#d5e3e6,color:#eef5f6
    classDef person fill:#0b1618,stroke:#ffa24d,color:#eef5f6
    class queue,gate,batch,tests,evidence,main,rework code
    class build,review agent
    class approval person
```

Cyan is code, white is an agent, orange is a person. The flow is a file: a project can add, remove or reorder its stages. Every flow is
checked when it loads, and one that could merge without a person's approval is refused.

## What it takes care of

| Problem | Answer |
|---|---|
| Two agents on the same files | A request reserves its areas; [`collision`](docs/modules/collision.md) also compares the functions each branch changes |
| Quota ends in the middle of a task | [`usage`](docs/modules/usage.md) forecasts it, several accounts work at the same time, and a task stays on its account |
| A test fails in a batch of ten branches | [`merge_train`](docs/modules/merge_train.md) tests positions of the batch in parallel, takes out the first branch that breaks it, and the rest goes on |
| A new test that proves nothing | [`mutation`](docs/modules/mutation.md) breaks the protected line and requires the test to fail |
| A verdict about an older commit | Every fact belongs to a commit. A new commit voids old results and approvals |
| A machine disappears | Its work is leased. The lease ends and the work returns to the queue |
| An agent runs in circles | [`loop_guard`](docs/modules/loop_guard.md) notices the repetition and asks for a warning, an interruption or a person |
| A secret in a diff or a log | [`secrets_gate`](docs/modules/secrets_gate.md) refuses the change; [`guard`](docs/modules/guard.md) blocks dangerous commands |
| "Why did it do that?" | `astronous why <request>` prints each decision with its rule, facts and reason |

## Quick start

Requires Python 3.11 or newer and Git (Git for Windows on Windows). The factory runs on Linux and
natively on Windows; [Platforms](docs/PLATFORMS.md) says what was proved on each.

Linux:

```sh
git clone https://github.com/Mateus-Az/astronous-factory.git
cd astronous-factory
python3 -m venv .venv && . .venv/bin/activate
python3 -m pip install -e .

astronous init                   # writes ~/.astronous/astronous.yaml and its secrets
astronous doctor                 # checks Python, Git, agent programs and folders
astronous validate               # lists every problem with its line and how to fix it
```

Windows (PowerShell):

```powershell
git clone https://github.com/Mateus-Az/astronous-factory.git
Set-Location astronous-factory
python -m venv .venv; .\.venv\Scripts\Activate.ps1
python -m pip install -e .

astronous init                   # writes %USERPROFILE%\.astronous\astronous.yaml and its secrets
astronous doctor                 # checks Python, Git, agent programs (.cmd included) and folders
astronous validate               # lists every problem with its line and how to fix it
```

Open `~/.astronous/astronous.yaml`, describe your agent program and your project, and set `enabled: true` on an account. The factory
never turns on an account by itself. Then:

```sh
astronous simulate my-project    # every decision, nothing started
astronous start                  # the coordinator
astronous worker machine-a       # on each machine that runs agents
astronous submit my-project "Add a dark theme" --done-when "the choice survives a reload"
astronous questions              # what waits for you
```

No account at hand? [Getting started](docs/GETTING_STARTED.md) takes one request all the way to `main` with a fake agent and a local
repository.

## Configure, do not fork

Projects, providers, accounts, machines, gates and limits are data. A web site, a library and a game run on the same code with
different files:

```yaml
gates:
  check: {steps: {check: [npm, test]}, uses: {cpu: 2, memory: 2GB}, timeout: 20m}

accounts:
  account-a: {provider: provider-a, enabled: true, home: ~/.agent-a, machines: [machine-a], limits: {agents: 4}}
  account-b: {provider: provider-a, enabled: true, home: ~/.agent-b, machines: [machine-a], limits: {agents: 4}}

projects:
  web-shop:
    repository: ssh://git.example/web-shop.git
    base: origin/main
    gates: {gate: check, tests: check, evidence: check}
```

Complete files: [web site](examples/web-site/astronous.yaml), [library](examples/library/astronous.yaml),
[game](examples/game/astronous.yaml). Every key: [CONFIGURATION.md](docs/CONFIGURATION.md).

## Status

| Part | State |
|---|---|
| Engine, coordinator, worker, adapters and the `astronous` command | On `main`, with tests on every push |
| Rules and skills, sandbox, prepared copies, proof of findings | On `main`; each one works once its settings exist |
| Code host, notices, signals, local panel | On `main`; the code host has only met an imitation of the service |
| Context pack, lessons | On `main`; every agent prompt uses them, a lesson once a person confirms it |
| Decomposer | On `main`; off until a limit says which request is broad, and a person accepts every plan |
| Quota ceilings, precheck, collision, visual check, cleanup | On `main`; the running factory uses each one once `astronous.yaml` declares it. Tested with invented projects only |
| One request from start to `main` | Works with real agents on a small project, one machine and one provider; not proven yet on many machines |
| 1,000 agents at the same time | The design target. Measured with simulated agents only: numbers and method in [`docs/SCALE.md`](docs/SCALE.md) |

## Documentation

| Page | Read it to |
|---|---|
| [Architecture](docs/ARCHITECTURE.md) | understand the parts and how they talk |
| [Configuration](docs/CONFIGURATION.md) | write your `astronous.yaml` |
| [Modules](docs/MODULES.md) | find the piece that does one thing; each has its own page |
| [Decisions](docs/DECISIONS.md) | learn why it is built this way |
| [Security](SECURITY.md) | know what is protected and report a vulnerability |

## Contributing

Read [AGENTS.md](AGENTS.md) first: it holds the architecture rules, the code standard and the definition of done, for people and agents
alike. One command runs everything that continuous integration runs:

```sh
python3 -m pip install -e '.[dev]'
bash scripts/check.sh
```

## License

[Apache License 2.0](LICENSE). You may use, change and distribute it, also commercially, under its terms.
