# Configuration

Everything the factory knows about your work is one file, `$ASTRONOUS_HOME/astronous.yaml` (default `~/.astronous`). It never lives in a
project repository, because an agent could edit it there. `astronous init` writes a first one, `astronous validate` checks it. Complete
examples: [web site](../examples/web-site/astronous.yaml), [library](../examples/library/astronous.yaml),
[game](../examples/game/astronous.yaml).

## Rules of the file

- **Names** of projects, accounts, machines and so on are yours: letters, digits, `.`, `_` and `-`.
- **Durations** are `30s`, `5m`, `2h`, `1d`. **Sizes** are `512MB`, `4GB` (1 KB is 1024 bytes); `memory` and `disk` always need the unit.
- **Commands** are lists of arguments. No shell reads them, so `[npm, test]` works and `npm test` is refused.
- **Inheritance.** Every entry starts from `defaults.<section>` (`project`, `machine`, `account`, `provider`, `adapter`, `gate`), and a
  project may start from another with `extends`. Mappings merge; lists and single values replace.
- **Secrets** never go in the file. Something that looks like one is refused.

Every problem is reported at once, with line, path and fix:

```
astronous.yaml:69: projects.puzzle-game.flow: unknown flow "carefull"; did you mean "careful"? Known: careful, standard
```

## Sections

`version: 1` is required. A key marked * is required too.

### `factory`

| Key | Default | Meaning |
|---|---|---|
| `listen` | `127.0.0.1:7410` | Address and port of the coordinator |
| `expose` | `false` | Must be `true` to listen on an address that other computers reach. A tunnel to `127.0.0.1` is safer |
| `hosts` | `[]` | Other names by which workers reach the coordinator; required with `0.0.0.0` |
| `secrets` | `{worker: secrets/worker, operator: secrets/operator}` | Files next to this one, readable only by you (mode 0600) |
| `lease` | `5m` | A machine that is silent this long loses its work. At least 3 heartbeats |
| `heartbeat` | `10s` | How often each machine reports |
| `limits.agents` | `40` | Agents at the same time, in the whole factory |
| `limits.queued_requests` | `10000` | Above this, new requests are refused; only requests in the first stage count, not those parked in the `backlog` |

### `people`

Who may decide: `approve_batch`, `answer_request`, `enable_account`, `spend`. Each is a list of names, given with `--by`.

### `adapters`

How to start, resume and read one kind of agent program. `start`* and `resume` are commands with the placeholders `{model}`, `{effort}`,
`{session}`, `{account_home}` and `{input_file}`. The other keys say how to read what the program prints:
[adapters](modules/adapters.md). `command` is built in.

### `providers`

| Key | Default | Meaning |
|---|---|---|
| `adapter`*, `models`* | | Which adapter starts it, and the models it accepts |
| `limits.agents` | `1` | Agents of this provider at the same time, over all its accounts |
| `uses` | `{}` | What one agent takes from its machine, such as `{memory: 1GB}` |

### `accounts`

| Key | Default | Meaning |
|---|---|---|
| `provider`*, `home`*, `machines`* | | `home` is the folder of its login, on each listed machine; `~` belongs to that machine |
| `enabled` | `false` | Only a person turns an account on, here |
| `limits.agents` | `1` | Agents on this account at the same time |
| `limits.<window>` | `100%` | Ceiling of one quota window, such as `week: 85%`. At or above it the account takes no new work |

**Reading the quota.** An adapter with `quota_reading` ([adapters](modules/adapters.md#reading-the-quota)) tells how much of each account is
used. New work then goes to the enabled account with the most room below its nearest ceiling, counting the agents that already run; a task
stays on its account until that account is paused or reaches a ceiling.

```yaml
adapters:
  agent-events:
    quota_reading:
      command: [agent-cli, limits, --json]   # run on the machine of the account, every 10 minutes
      windows: {week: {used: weekly.used_percent, resets: weekly.resets_at, length: 7d}}
accounts:
  account-a: {provider: provider-a, home: ~/.agent-a, machines: [machine-a], limits: {agents: 3, week: 85%}}
```

`astronous status` shows `week 47% of 85% (4m ago)`, or `no quota reading`; without one, accounts are used in turn until the provider refuses.
A ceiling for a window that no adapter reads is refused.

Once a pace is known, the line goes on: `; 32.4%/day, 6.5%/day lasts, ends in 23h`: the pace of use, the one that reaches the ceiling just at
the renewal, and when the ceiling is reached, shown only when that comes first. The same values are in the accounts of `status` and of the
[panel](modules/panel.md)'s capacity answer. They are a report: no work is slowed or refused because of them.

Several accounts of a provider work side by side and a task stays on its account. Using more than one has to respect the terms of the
provider.

### `machines`

| Key | Default | Meaning |
|---|---|---|
| `capacity`* | | Free names and amounts, such as `{agent: 4, cpu: 8, memory: 16GB, gpu: 1}`. Jobs ask for them in `uses` |
| `keep_free` | `{}` | `memory` and `disk` that the factory never takes |
| `wrap` | `[]` | Command prefix that limits an agent, with `{memory}`; without it a runaway agent is not contained |
| `sandbox` | | `isolated` or `strict`: every agent and check runs in the [sandbox](modules/sandbox.md), or not at all. Not together with `wrap` |
| `workspaces` | | Limits of its [pool of copies](modules/workspaces.md): `{limits: {copies: 200, disk: 100GB, keep_free: 10GB}, lease: 1d}` |
| `hold` | `{}` | What its owner may need at any time, to the program that says so: `{gpu: [command, argument], all: [command]}`. See below |
| `reference` | `false` | Only these machines run the `tests` that count, so a green run elsewhere is never proof |
| `paid` | `false` | Used after the others, and reported when idle |

**A machine shared with a person.** Each entry of `hold` names a resource of `capacity`, or `all` for the whole machine:

```yaml
machines:
  machine-a:
    capacity: {agent: 4, cpu: 8, gpu: 1}
    hold: {gpu: [owner-needs-gpu]}   # builds go on; whatever takes `gpu` waits
```

The worker runs the program every 15 seconds, without a shell and with 5 seconds to answer. Exit code 0 means that the owner needs it, so no
new work takes it; any other code means that it is free. A program that is late or cannot start holds too. Work that already runs goes on,
and `astronous status` shows the reason. A job is kept back only if it says what it takes: give the gate `uses: {gpu: 1}`.

### `gates`

A named set of commands that pass or fail.

| Key | Default | Meaning |
|---|---|---|
| `steps`* | | Name to command, run in order |
| `variants`, `files` | | Evidence: every variant must leave files that match, with `{variant}` as placeholder |
| `uses` | `{}` | What it takes from its machine |
| `timeout` | `20m` | Longer than this is a failed attempt |
| `unavailable` | `[]` | Exit codes of a step that mean "the machine failed, not the code", such as `[2, 75]`. See below |
| `pool` | | Machines that only the steps reach, best first, each with `slots` (1) and `wait` (`0s`). See below |
| `ran` | | File in the project where the steps list the tests they ran; see [precheck](modules/precheck.md) |

**A check that calls another machine.** A step that fails sends the work back to its builder. When the step runs its build elsewhere, give the
codes with which it says that the other machine did not answer:

```yaml
gates:
  site-full: {steps: {build: [tools/remote-build, --wait]}, unavailable: [75]}
```

Such a result is no answer: it spends one attempt of the job, is tried again after the usual wait, first on a machine that was not tried, and
after the last attempt a person is asked, with the last lines of the output. `retry` then checks the same commit again. The builder hears
nothing of it, and the search for the member that breaks a batch never calls the base broken because of it. A step that failed with any
other code has judged the code, and that counts. Choose codes that your tools use for nothing else.

**A pool of temporary machines.** Rented or notebook machines have no worker. A gate may name them in order of preference; the factory
picks the first with a free slot, and the command of the gate does the transport:

```yaml
gates:
  scenes:
    steps: {capture: [tools/remote-capture, "{machine}"]}
    unavailable: [75]                  # required: the machine is missing, full or lost
    pool:
      gpu-a: {slots: 3, wait: 2m}      # worth two minutes of waiting before gpu-b is used
      gpu-b: {slots: 1}
```

- **What the command gets.** `{machine}` in its arguments, and `ASTRONOUS_POOL_MACHINE` and `ASTRONOUS_POOL_RUN` in its environment. The
  second is a name for this run alone: do all work in a folder of that name there, and never change files that other tasks share.
- **A full machine** sends the job to the next one. With `wait`, a job stays behind the full slots of that machine until it has been in
  its stage that long. A job that waits has no process and no connection; it is an entry in the queue.
- **A machine that is missing or lost.** A step that ends with a code of `unavailable` is followed by a pause of 10 seconds, and all steps
  run once more on the same machine, with the same `ASTRONOUS_POOL_RUN`: a command that finds its finished result there only has to bring
  it back. After a second such end, nobody is sent to that machine for 5 minutes, the job goes to the next one, and the attempt is not counted.
- **Slots belong to the machine.** Gates that name the same one share its slots and must give the same number.
- **Money.** The factory never starts or stops one of these machines: there is no setting for it, and one that is off is only skipped.
- `astronous status` lists the slots in use of each machine, and why one is skipped.

The steps still run on a machine with a worker, which needs the login and the network of the transport. One with `sandbox` gives them
neither: keep the gate away from it with a capacity of its own, such as `uses: {remote: 1}`. Give the transport a time limit: a command that
hangs ends at the `timeout` of the gate, which is a counted attempt.

**A base that fails by itself.** When the steps of a batch fail on its base alone, nobody is blamed: an alert says so once, with the last
lines of the output, and `status` and `why` show `held: ...`. The group starts again when the base moves, or at once with
`astronous resume project <name>`.

### `flows`

`standard`, the packaged flow, always exists. Another one starts from exactly one of `builtin: standard`, `extends: <flow>` or
`file: flow.yaml`, and may change `limits` and `stages`:

```yaml
flows:
  careful: {extends: standard, limits: {reworks: 1}, stages: {request.review: {deadline: 2h, attempts: 3}}}
```

The keys of a flow are in [engine](modules/engine.md). Moves that the request state would refuse are refused here.

### `projects`

| Key | Default | Meaning |
|---|---|---|
| `repository`* | | Address that Git on the machines can fetch and push |
| `repositories` | | In place of `repository`, for a project with several: name to its own keys, see below |
| `gates`* | | A gate for each job of the flow; the packaged one runs `gate`, `tests` and `evidence`, and `preview` and `after` if you name them |
| `base` | `origin/main` | Branch that receives the work |
| `flow` | `standard` | |
| `weight` | `1` | Share of the places when projects compete |
| `workspace` | | Every job gets a copy from the [pool](modules/workspaces.md) instead of a checkout of its own. `{}` is enough; `prepare` and `key_files` install dependencies once. For large projects |
| `limits.agents` | `10` | Agents on this project at the same time |
| `limits.open_requests` | as `limits.agents` | Requests that started and are not in main yet, whether an agent works on them or not |
| `reviewers` | `[code]` | Roles that must approve. A role that judges pictures needs a gate for `preview`, or the request has none before its batch |
| `profiles` | | Kind of work to the files it covers: `{ui: {areas: ["src/ui/**"]}}` |
| `enabled` | `true` | |
| `accounts` | all | The only accounts that may work on it: `[account-a]`. No other one is used, also when these are paused or used up |
| `areas` | `optional` | `required` refuses a request that a person sends or edits without areas. Issues and signals name none and are still taken |
| `automatic.approve` | `false` | The factory approves its own batch once its tests and evidence passed on its commit; a failed or missing check still asks a person in `people.approve_batch` |
| `extends` | | Another project to start from |

**Several repositories, one project.** Write the project once, with what its repositories share, and each repository with what it changes:

```yaml
projects:
  shop:
    accounts: [account-a]
    gates: {gate: fast, tests: full, evidence: pages}
    repositories:
      web: {repository: ssh://git.example/web.git}
      api: {repository: ssh://git.example/api.git, gates: {gate: library}}
```

Each one keeps its own queue, base and batches under the name `<project>-<repository>`: send work with `astronous submit shop-web`. Limits
count for each repository. `astronous pause project shop` and `resume` reach all of them, and a board gets `shop` as their `group`.

**Finish before starting.** A request is open from the first time its builder really runs until it reaches main or is cancelled: also while
a check runs, while it waits for its batch, and while a person has to answer. With `limits.open_requests` open, a request that never started
stays in the queue and `astronous why` says so. One that started is never held back by this limit, also when you lower it. A start that the
machine could not make (`launch`) does not count. The default is the number of agents, because what is open beyond that only waits for one.
Raise it when much of the time goes to long checks or to people who answer late: a project with `agents: 1` starts nothing new while its
only open request waits for an approval. A factory from before this key gets the default when it is updated; to keep what it did, write a
number as large as `queued_requests`.

**Pictures of each request.** `gates: {..., evidence: shots, preview: shots}` runs the gate `shots` on each request after its `gate`
passes and before its reviewers, on the request's own commit. Its files go to the reviewers with the diff, so a role that judges pictures,
such as `image`, can be one of the `reviewers`. When it fails, the request goes back to its builder with the reason, not the batch. A project
without `preview` behaves as before.

**A step after the merge.** `gates: {..., after: publish}` runs the gate `publish` once for each merged batch, at exactly the merged commit:
to make a build available, deploy to a development channel or warm a cache. The requests are in main before it starts and stay there. A
failure is tried again like any other job (3 times in the packaged flow); then `astronous questions` asks a person: `retry` runs it
again, `accept` or `cancel` goes on without it. Good to know:

- If a machine disappears in the middle, the step starts again on another one. Make the command safe to repeat.
- The next batch does not wait for it, so a late try may follow the step of a newer batch. A command that must never go back has to compare
  commits itself.
- A factory that ran before this step existed keeps its flow until a person runs `astronous activate standard`.
- On a machine with `sandbox` it has no network and no login, like every check. To choose its machine, give one a capacity of its own, such
  as `publish: 1`, and the gate `uses: {publish: 1}`.

### `rules`

`rules.<module>` holds the settings of a library, with the keys of its page in `docs/modules/`. The same settings may live in
`$ASTRONOUS_HOME/config/<module>.yaml`, never in both. What an agent is told and what the factory learns need no setting; these change it:

```yaml
rules:
  context_pack: {budget_bytes: 12000}              # most that a prompt says besides the task and the diff; 32768 without it
  lessons: {collect: true, max_proposals: 200}     # read when the coordinator starts
  decomposer: {broad_from_areas: 4, broad_from_characters: 6000}   # off without it: a planner cuts such a request
  cleanup: {captures: {roots: [/srv/captures]}}    # list what finished requests left, every hour; removes only with `apply`
  collision: {}                                    # compare delivered requests before their batch; off without it
  visual_check: {captures: shots, scenes: [{id: cart}]}   # judge the frames of the evidence gate; off without it
  precheck: {}                                     # look at the diff before a gate runs its steps; off without it
```

When the change requires tests (`mirrors` of [precheck](modules/precheck.md)), every step of the gate gets their names in
`ASTRONOUS_REQUIRED_TESTS`, one per line. A gate with `ran: <file in the project>` also fails when its steps pass and a
required name is not a line of that file.

[context_pack](modules/context_pack.md) says what each prompt contains, [lessons](modules/lessons.md) how a person confirms one, and
[decomposer](modules/decomposer.md) what a person is asked before a request is cut. The running factory reads `cleanup`, `collision`,
`visual_check` and `precheck` only from here; the same settings in a file of their own serve their commands.

## Refused and warned

Refused, besides wrong keys, types and references: a job that asks for more than any machine can offer; `tests` that fit no reference
machine; a flow job without a gate; a secret in the file, or a secret file that others can read; a merge without an approval.
Warned: no account is enabled; a provider has one account, so its work stops when that quota ends.

## Changing it while the factory runs

`astronous reload` reads and checks the whole file. With one problem nothing changes. Files are never watched, because an agent may be able
to write them.

- Lower limits stop nothing that runs; they only hold new work. Open jobs keep the settings they started with.
- A project, machine or account with open work cannot disappear: pause it, wait, then remove it.
- `listen` and `secrets` change at the next start. A changed flow stays inactive until a person runs
  `astronous activate <flow>`.
