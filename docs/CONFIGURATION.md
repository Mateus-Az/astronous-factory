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
| `limits.queued_requests` | `10000` | Above this, new requests are refused |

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
| `gates`* | | A gate for each job of the flow; the packaged one runs `gate`, `tests` and `evidence`, and `after` if you name one |
| `base` | `origin/main` | Branch that receives the work |
| `flow` | `standard` | |
| `weight` | `1` | Share of the places when projects compete |
| `workspace` | | Every job gets a copy from the [pool](modules/workspaces.md) instead of a checkout of its own. `{}` is enough; `prepare` and `key_files` install dependencies once. For large projects |
| `limits.agents` | `10` | Agents on this project at the same time |
| `reviewers` | `[code]` | Roles that must approve. A role that judges pictures is refused: a request has none before its batch |
| `profiles` | | Kind of work to the files it covers: `{ui: {areas: ["src/ui/**"]}}` |
| `enabled` | `true` | |
| `extends` | | Another project to start from |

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
`$ASTRONOUS_HOME/config/<module>.yaml`, never in both.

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
