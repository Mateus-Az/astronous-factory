# Architecture

Astronous Factory runs many coding agents against one or more Git repositories and lets only reviewed, tested, approved work reach
the main branch. This page explains how it is built. Each statement points at the module that does it; the module pages are in
[MODULES.md](MODULES.md), and the decisions behind the design are in [DECISIONS.md](DECISIONS.md).

## The problem

With one agent, a person can remember the steps: build, check, review, merge. With dozens, three things go wrong:

- **Steps are skipped or repeated.** An agent told to "run the tests" sometimes does not, and a restart repeats work that already ran.
- **Resources collide.** Two agents edit the same files, or one account is used until its quota ends while another sits idle.
- **A failure has no owner.** A machine that vanished and a test that failed look alike, so good work goes back to rework.

## The principle

**Code decides, agents execute, people approve.**

| Who | Does | Never does |
|---|---|---|
| Engine (code) | Chooses the next step, machine, account, retry and batch | Calls a language model to decide |
| Agent | Writes code, or returns a verdict with evidence in a fixed format | Picks its next task, or skips a gate |
| Person | Approves, answers questions, enables accounts, spends money | Remembers a step the engine could check |

Everything that varies between projects (flows, gates, providers, accounts, machines, limits) is data in `astronous.yaml`
([CONFIGURATION.md](CONFIGURATION.md)). The code assumes no language, product, Git host or provider.

## The life of a request

```mermaid
flowchart TD
    submit(["astronous submit"]) --> queue
    queue -->|"R6 plan accepted, no open dependency"| build
    build -->|"R7 delivered"| gate
    gate -->|"R15 passed"| review
    gate -.->|"R39 passed, preview declared"| preview
    preview -.->|"R41 passed"| review
    preview -.->|"R40 failed"| rework
    gate -->|"R14 passed, no review missing"| batch
    review -->|"R20 approve"| batch
    gate -->|"R13 failed"| rework
    review -->|"R18 changes"| rework
    rework -->|"R21"| queue
    queue -.->|"R34 broad, when declared"| plan
    plan -.->|"R35 whole, R36 a person decided"| queue
    queue -->|"R4 plan refused, R5 dependency cancelled"| escalated
    build -->|"R8 blocked, R9 advice, deadline"| escalated
    review -->|"R19 unsure"| escalated
    escalated -->|"R22 retry"| queue
    escalated -->|"R33 retry, never judged"| gate
    escalated -->|"R23 accept"| batch
    escalated -->|"R24 cancel"| cancelled
    queue -->|"R1 cancel requested"| cancelled
    queue -->|"R43 hold requested"| backlog
    backlog -->|"R44 released"| queue
    batch --> assemble
    subgraph batch_flow ["one batch carries many requests"]
        assemble -->|"B4"| tests
        tests -->|"B7"| evidence
        evidence -->|"B10"| approval
        approval -->|"B16 a person approved, base unchanged"| merge
        assemble -->|"B5"| isolate
        tests -->|"B8"| isolate
        evidence -->|"B11"| isolate
        isolate -->|"B13 culprit named"| closed
    end
    merge -->|"git.merged"| main
    main -.->|"B27 the project names a step after the merge"| after
    closed -.->|"culprits return to rework, the rest to batch"| rework
```

1. A person sends a request with `--done-when`, optional `--area` (the files it may change) and `--after` (requests it waits for).
2. In `queue` the engine waits for a plan and for dependencies, then orders a builder agent. The order names the machine, account,
   model and effort, and reserves the request's areas so that no other builder edits them.
3. The builder works in its own Git tree and leaves a commit. The worker scans the commits for secrets before it keeps them.
4. The `gate` runs the declared checks on that exact commit. A failure goes to `rework`; the builder's next round sees the reasons.
5. `review` starts one read-only agent per missing role. Each returns a verdict (`approve`, `changes`, `unsure`) with findings.
6. Requests in `batch` are grouped by the merge train. The batch is assembled, then `tests` and `evidence` run on the whole.
   A failure starts `isolate`, which names the culprit; only the culprit returns to rework.
7. `approval` asks a person. The answer counts only for the commit that was shown. After it, the engine orders the `merge`.
8. A request reaches `main` only when Git proves the merge. Then leftovers (worktrees, processes) are cleaned up if proven safe.

## Who owns which state

| State | Owner | Where | Written by |
|---|---|---|---|
| Request and batch: stage, commit, round, version | Coordinator | `subjects` table (SQLite) | `moves.py`, inside the transaction of a cycle |
| Whether a move is valid | `engine.state` | `state.yaml` | Pure functions; a refused move is never forced |
| Orders and their results | Coordinator | `jobs` table, keyed by the engine's action key | `ledger.py` (orders), `jobs.py` (results) |
| What was decided and why | Coordinator | `journal`, `decisions` | `ledger.py`, in the same transaction as the orders |
| Facts | Coordinator | `facts` table | The coordinator; workers only for a short list (see Security) |
| Questions and answers | Coordinator | `questions` table | `people.py`; refuses a stale commit |
| Machine lease and measured capacity | Coordinator | `machines` table | One heartbeat per machine |
| Work folders, Git trees, results waiting to be sent | Worker | Its own `root` on each machine | `worker/folders.py`, `spool.py` |
| Configuration and secrets | A person | `$ASTRONOUS_HOME`, outside every repository | `astronous init`, then edited by hand |
| Who is due, who waits for a place | Coordinator | Memory only | Rebuilt from the tables at every start (`memory.py`) |

The database is SQLite in WAL mode. `decide` never opens it: it receives values and returns actions.

## The engine

`engine.decide(flow, state, facts, now) -> list[Action]` is a pure function. It reads no file, process, clock or environment, and it
sorts its input, so shuffled input gives the same actions. Any recorded decision can be decided again:
`astronous replay REQUEST` (`coordinator/replay.py`) repeats each one from its stored facts and compares the bytes.

- **A fact has three answers:** known, absent (somebody looked and it is not there) and unknown (nobody could look). Unknown never
  advances, rejects or cleans; the subject waits and the reason names the fact. Every comparison with an absent fact is false.
- **A fact is bound to what it describes:** a commit, round, stay, work item or episode. About another one it counts as absent, so
  a new commit voids old verdicts and approvals.
- **The first true rule wins.** `always` rules run first, then the rules of the stage. Every subject gets at least one action; if
  nothing can happen it gets a `wait` with a reason, a time to look again and the facts that wake it.
- **The set of actions is closed:** `move`, `start_agent`, `run`, `merge`, `clean_up`, `stop_work`, `close_work`, `create_batch`,
  `ask_person`, `notify`, `alert`, `wait`. A new gate or provider is configuration, not a new kind.
- **`check_flow` refuses a flow at load** if it contradicts itself: an unreachable stage, a `merge` rule that does not read
  `[approval.answer, ==, approve]` from the `answers` collector bound to the commit, a job that retries without `attempts`.

### The rule table of the packaged flow

`engine/flows/default.yaml`. Times and limits there are starting values, not measurements.

| Stage | Rules |
|---|---|
| any stage | R1 cancel requested, to `cancelled`. R2 Git says merged, to `main` (not in `backlog`, `queue`, `plan`, `build`, `rework`). R3 no gate result for the current commit: back to `gate` (only from `review` onwards) |
| `backlog` | R44 the hold was released, to `queue`. Nothing starts here; a person parked the request. Without a decision in a week: an alert |
| `queue` | R43 a person asked to hold it, to `backlog` (checked first). R4 plan refused or R5 dependency cancelled, to `escalated`. R6 plan accepted and no open dependency: start the builder, to `build`. R34 a broad request, only where `rules.decomposer` says what is broad: start the planner, to `plan` |
| `plan` | R35 the planner finds one piece enough, to `queue`. R37 it proposes slices: ask a person. R36 accepted or refused, to `queue`; an accepted plan created the other slices first. R38 no plan yet: start the planner again |
| `build` | R7 delivered, to `gate`. R8 blocked, R9 loop guard says escalate: to `escalated`. R10 loop guard says stop, R11 message overdue: stop the builder. R12 no delivery: start the builder |
| `gate` | R13 failed, to `rework`. When the same commit was judged before, its verdict still counts: R30 changes, to `rework`; R31 unsure, to `escalated`. R14 passed with no review missing, to `batch`. R39 passed, where the project names a gate for `preview`, to `preview`. R15 passed, to `review`. R16 no result: run the gate |
| `preview` | R40 failed, to `rework`. R41 passed, to `review`; its files go to the reviewers. R42 no result: run the gate of `preview` on the request's commit |
| `review` | R32 the gate failed meanwhile, to `rework`. R17 start one reviewer per missing role. R18 changes, to `rework`. R19 unsure, to `escalated`. R20 approve, to `batch` |
| `rework` | R21 to `queue`; past `reworks` (2) the move goes to `escalated` instead |
| `escalated` | R33 retry of a delivery whose gate gave no answer, to `gate`. R22 any other retry, to `queue`. R23 accept (only if the gate passed), R24 cancel. R25 no answer yet: ask a person |
| `main`, `cancelled` | R26 to R29: clean up leftovers proven safe; alert on leftovers that are not |
| batch, merged | B27 the project names a gate `after`: run it at the merged commit (B28 to B31). Tries spent, to `unfinished`, where a person says to try again or to go on without it (B32 to B34) |
| batch | B1 members changed, to `closed`. B2 merged, to `main`. B3 base moved, back to `batch`. B4 to B15 assemble, test, collect evidence, isolate. B16 approved and base unchanged, to `merge`. B17 rejected, to `closed`. B18 ask a person. B19 merge |
| watched | W1 a batch plan is ready: create the batch. W2 to W9: idle machine, leftovers, collisions, low storage, exhausted quota, a flow problem, a base that fails by itself |

Things that are watched (a repository, a machine, an account, the flow itself) have no stages. Every true rule acts, once per episode.

### Places

A job that needs a place reads `offers/<job>/<profile>`: a list of `{id, machine, account, uses}`, best first. The engine takes the
first offer with room, counting what other decisions of the same cycle already reserved. A limit it cannot read counts as 0.
The ranking itself (`placement.py`, `model_policy`) is outside the engine.

## Coordinator and workers

**Coordinator** (`astronous.coordinator`). One process per factory. One thread writes: commands are queued, committed in groups of up
to 64, and a second thread copies the log to disk. A cycle takes the subjects that are due, collects their facts, calls `decide` for
each in fair order (`fairness.py`: work in progress first, then projects take turns by weight), and `ledger.py` stores the record, the
moves and the jobs in **one transaction**. It never starts a process and never connects to a machine.

**Worker** (`astronous.worker`). One per machine, started with `astronous worker <machine>`. It joins, claims jobs that fit its free
capacity, runs each in its own folder and Git tree, and sends results in one grouped heartbeat. It decides nothing: whether a result
is good, and what follows, is read by the coordinator (`results.py`).

```mermaid
sequenceDiagram
    participant W as Worker (machine-a)
    participant C as Coordinator
    participant E as Engine (decide)
    W->>C: join: boot id, holding
    C-->>W: session, jobs to keep or stop
    loop every heartbeat
        W->>C: measured capacity, results, observed facts, receipts
        C->>C: renew one lease for the whole machine
        C-->>W: accepted, refused, jobs to stop, messages
    end
    C->>E: facts of the subjects that are due
    E-->>C: actions
    C->>C: store decisions, moves and jobs in one transaction
    W->>C: claim by free capacity
    C-->>W: job with its full specification
```

A job specification (`specs.py`) carries everything the worker needs, so a job keeps its meaning after a configuration reload.
**Adapters** (`astronous.adapters`) start, watch and stop an agent or a command from declared data: the command to run, how to read
its events, which exit codes mean a quota or a lost login. No provider is named in code.

## How it scales

The target is 1,000 parallel agents and 10,000 queued requests. The mechanisms that serve it:

- **Cost follows change.** `engine.schedule`, used through `coordinator.memory`, keeps who is due. A subject sleeps until its `wait` time or until
  a fact it reads changes. A free place wakes the first two who could take it, not everybody. A cycle looks at most at 500 subjects.
- **A cycle with nothing new writes nothing.** A wait is recorded only when its reason changes.
- **One heartbeat per machine,** not per agent. One lease covers all its jobs.
- **Workers send a fact when it changes.** The coordinator rewrites an unchanged observation at most once a minute.
- **One writer, grouped commits,** and a pool of read-only connections for everything else.

**Measured with simulated agents.** [SCALE.md](SCALE.md) has 10,000 requests and 1,000 simulated agents on the real coordinator, and 200
real but light processes. Nobody ran 1,000 live agents.

## Failure handling

| Failure | What happens |
|---|---|
| Coordinator stops in a cycle | Decisions, moves and jobs are one transaction: all stored or none. A job created in a cycle is held until that decision is on disk. `tests/e2e/test_load.py` kills the coordinator with 16 requests on two machines and expects each to land once with one builder start |
| Same order produced twice | The action key is unique (`<subject>/<job>/e<stay>/<basis>/a<try>`); a stored key is not ordered again |
| Order sent, outcome unknown | The job stays with its worker until the lease plus `lease_grace` ends; only then may it start again |
| Worker stops renewing | After the lease plus `lease_grace` the engine orders `close_work`; only then may another worker start the job |
| Late answer from an old worker | The job token no longer matches; the answer is recorded and changes nothing |
| Machine sleeps past its lease | The worker counts with `CLOCK_BOOTTIME`, and without a lease it stops its jobs |
| A check fails | It is a result: `rework`, counted by `reworks` (2) |
| A machine or provider fails | It is not a result: counted by `attempts` (3), retried after 60 s, doubling to 30 min; a provider that says when to return costs no attempt |
| A fact cannot be read | Unknown: the subject waits with a reason. |
| A stage takes too long | The stage `deadline` moves the subject to `escalated`, or alerts once |
| Stale decision | A move about an older version of the record is `stale` and changes nothing |
| Database damaged or written by another version | The coordinator refuses to start; it never replaces the file with an empty one |
| Disk full | The command fails with `StorageError`; one failing command is undone alone |
| Loops | `moves_without_person` (40) sends a subject to `escalated` |

## Security boundaries

What an agent can reach while it runs is covered in [THREAT_MODEL.md](THREAT_MODEL.md). The boundaries of the factory itself:

- **Agents do not decide.** A verdict is read from a file the agent must write in a fixed format; what it prints is never an answer.
- **Approval cannot be skipped.** A flow whose `merge` rule does not require a person's `approve` bound to the commit is refused at load.
  The engine has no action that enables an account or spends money; it can only ask.
- **A worker may report only a short list of facts** (`git.merged`, `agent.advice`, leftovers, `base.commit`, `collision.open`,
  `machine.leftovers`). It cannot write a verdict, a gate result or an approval.
- **Jobs get a short environment.** Only `PATH`, `HOME`, locale and a few more are passed on; the worker's secrets do not reach a job.
- **Git runs with hooks off and prompts off.** A job's tree has its push URL disabled; only the worker publishes a branch.
- **Commits are scanned** for secrets and private data before the worker keeps them.
- **Text from requests, repositories and logs is data.** Commands are argument lists, never shell strings; prompts quote request text.
- **Configuration lives outside repositories,** because an agent could edit it there. Secrets are files with mode 0600.
- **The coordinator listens on `127.0.0.1`** unless `factory.expose` is true. Workers and the command line each send their own bearer
  secret (the receiving side is in the unbuilt service). `--by` must be listed in `people` for that question; it is a name, not a
  second proof of identity.
- **Command output is masked** by the secrets gate before it becomes a reason, so a secret in a log is not stored.
- **Destructive cleanup** lists first and removes only what is proven to belong to the factory.

## What is not built yet

- **A measurement with live agents at scale.** In [SCALE.md](SCALE.md) the agents are simulated or light scripts.
- **Batches in the command line.** `status` and `why` accept request ids only, so a batch is read through its requests.
- **Known limits, each written where it lives.** Areas match by exact name (`ui` does not block `ui/menu`); a squashed or rebased merge reads as not merged; on Windows
  a program cannot be asked to end, so it ends at once ([Windows audit](WINDOWS_AUDIT.md)).
