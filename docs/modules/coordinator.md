# coordinator

Package `astronous.coordinator`. Keeps the state in SQLite, hands out leased work and answers the local API. One process, one writing
thread. What happens next is decided by `engine`. The coordinator never starts a program and never connects to a machine: workers call
it, and Git, builds and captures are jobs.

## How it works

1. **Cycle.** Take the subjects that are due, collect their facts, call `engine.decide`, and store the record, the moves and the jobs in
   one transaction. A crash leaves all of it or none. When nothing changed, nothing is written.
2. **One writer.** Changes from every thread go to one that commits up to 64 together, each in its own savepoint. A second thread copies
   the log to the disk.
3. **Lease per machine.** One row renews every job of a machine, so a heartbeat is one write. A result needs the token of its job; a late
   or unknown one changes no row, and the same one twice has one effect. Lost work is released after the lease and the flow's `lease_grace`.
4. **Limits.** `factory`, `project:`, `provider:`, `account:`, `machine:<id>/<resource>` and `pool:<machine>`. An agent uses the first five,
   a command its machine and, when its gate has a [pool](../CONFIGURATION.md#gates), one slot of a machine of the pool. `open_requests:<project>` is held by a request and not by its jobs: from the order of its first builder until it ends, or until
   that one ends without having run. It is counted again from the tables at every start. A machine takes nothing while its worker is
   silent for three heartbeats, or below `keep_free`. What its owner keeps with `hold` has a limit of 0 until the worker reports that it is
   free, and the reason is in `status`.
5. **Fair order.** Work in progress first, which includes a request that is back in the queue after its builder ran; then the project with the
   least in use for its weight; inside it requests that really started, then waiting time, with one point of priority worth 30 minutes. A
   freed place wakes a few candidates, not the whole queue.
6. **Accounts.** `model_policy` chooses. A task keeps its account and its conversation; new tasks go to the one with the most projected room: percent
   left below the nearest ceiling of its windows, less what the running agents may use. At a ceiling (`limits.week: 85%`) it takes no work
   until a reading or the renewal says otherwise. A switch
   is written in the decision with its reason. Only a person enables an account. Using several has to respect each provider's terms.
   **An account that fails at once** is paused when the flow sets `limits.fast_failures` (0, the default, is off): that many agent
   runs of it in a row end with the same cause (`exit`, `crash`, `invalid_output`, `launch`), each in under `limits.fast_failure`
   (60 s). One question of `enable_account` is opened, and those runs no longer count as tries, so the requests are placed elsewhere.
   A success, a slower or a different failure starts the count again, and so does a resume. A person resumes the account.
   **A machine without room** ends a run as `launch` with a wait. The coordinator keeps the wait, as for a refused quota: the run is not
   a try, the request does not go to that offer until then, and no account is paused.
   **A pool of a gate** becomes offers in the order of the file, `<worker machine>/<pool machine>`, so the engine takes the first with a
   free slot. When a job ends as `launch` with `pool_machine_away`, the table `pool_machines` keeps the reason and the time until which
   nobody is sent there; the run is not a try. An offer behind a full machine with `wait` carries `opens_at`, the time the subject entered
   its stage plus that wait. `status` has `pool_machines`: `used`, `slots`, `reason` and `away_until` of each.
   **Requests without areas** share one area with a limit of 1. While one is refused it, `status <id>` and `why` name the request that
   holds it. A project with `areas: required` refuses a submit or edit by a person that names none; issues and signals cannot name
   areas and are still taken.
7. **People.** An answer counts only from a name in `people`, and only for the commit that was shown.
   **A project with `automatic: {approve: true}`** has the factory answer `approve` to the approval of its own batch, through the same
   record as a person's answer, by `factory`, when `tests.result` and `evidence.result` both passed on the batch's commit. A failed,
   missing or older check leaves the question to a person, and the outcome of the question names it (`asked: tests.result is missing`).
   `why` shows the reason of the approval on the batch. It never rejects, and the count of moves without a person goes on. Off by default.
8. **What must survive a power cut** (a new request, an answer, the decision to merge) waits until it is on the disk. After an unclean end
   nothing is granted until every machine that may still run something has joined or its lease has passed.

| File | Responsibility |
|---|---|
| `service`, `runtime`, `active` | threads, shared parts, configuration in use |
| `server`, `api`, `worker_routes`, `operator_routes` | HTTP, routing, one method per route |
| `database`, `schema`, `writer`, `store`, `rows` | storage |
| `cycle`, `planning`, `memory`, `waiting`, `free_places`, `facts`, `snapshot` | one cycle; `planning` is pure |
| `ledger`, `orders`, `moves`, `batches`, `held_groups`, `people`, `self_approval` | what an action changes |
| `jobs`, `leases`, `sync`, `results`, `specs` | work of the machines; `results` and `specs` are pure |
| `briefing`, `nearness`, `confirmed_lessons`, `lesson_keeper`, `rejections` | what an agent is told besides its request: earlier tries, [who works nearby](messaging.md), [lessons](lessons.md), notes of people; a reviewer also gets what the builder [contested](roles.md) since it last judged and up to 20 evidence files of the present commit |
| `capacity`, `fairness`, `placement` | limits, order and offers, all pure |
| `slices`, `splitting` | which request is broad and whether its [plan](decomposer.md) is sound; opening what a person accepted |
| `intake`, `queries`, `board`, `activation`, `blobs`, `retention`, `cleaner` | requests, reading, flows, evidence files, cleaning |

Three threads beside the decisions speak to the outside, each only when its file in `config/` asks for it: [notices](notices.md) tells
people what waits, [host](host.md) connects issues and pull requests, [signals](signals.md) turns outside causes into requests. A slow
or broken one delays no decision. They use the same checks as the operator routes.

`GET /v1/board` is one answer for a kanban board: the stages of each project with their totals, by name, and a card per request with
its number in the project, what runs for it now (agent or check, account, model, machine, start), the last agent, the agent time until now and the open question. It
carries up to 500 open requests per project and 50 that ended in the last 7 days; the totals count all. Read it every few seconds; times
are the coordinator's, so count from its `now`.

`GET /v1/reports/{quota,cost,quality}` gives the [panel](panel.md) what was measured: the last forecast and summary of
[usage](usage.md), and how the reviews of this factory went. A report nobody measured is 404 and not zero.

Without a usage summary, `reports/cost` answers from the database (`"source": "database"`, computed by
`astronous.observability.spending`) with the tokens of every agent job that ran and ended:

- by `providers`, `accounts`, `models` and `roles`; `tokens` is input, output and cache writes, `cache_read` is apart;
- `requests`: the rounds and tokens of each (the 100 most expensive are listed; count and mean cover all);
- `without_delivery`: the tokens of failed or lost jobs and of cancelled requests, each job once, and their share.

No price is known there: `cost` and `total` are null. `tokens` is null, shown as "no reading", where no job reported a count;
a job without one adds nothing and is counted in `jobs_without_reading`, so totals and shares are then lower bounds or partial.
The counts are the `usage` object the [adapter](adapters.md) picked from the output of the agent, under `input_tokens` or
`prompt_tokens`, `output_tokens` or `completion_tokens`, `cache_creation_input_tokens`, `cache_read_input_tokens`,
`cached_input_tokens` (part of the input), or else `total_tokens` or `tokens`. An adapter keeps the last such event of a run.

LIMIT: each answer reads every agent job; keep running totals when that takes too long. A request of a project that left the
configuration does not count as cancelled.

## API

`service.serve(loaded, home, stop)` runs until the event `stop` is set. `astronous start` sets it at Ctrl+C, at SIGTERM and, on Windows,
where SIGTERM never arrives, at Ctrl+Break; the state is then closed and the exit code is 0. State lives in `$ASTRONOUS_HOME`: `state.db`, `evidence/`, `attachments/`,
`coordinator.lock`. Routes are under `/v1`, in JSON, with `Authorization: Bearer <secret>`:

| Secret | Routes |
|---|---|
| worker | `POST machines/{id}/join`, `claim`, `sync`; `PUT evidence/{sha256}`; `GET evidence/{sha256}` (for a reviewer of pictures) |
| operator | `requests` (create, list, show, `explain`, `replay`, `cancel`, `hold`, `release`, `edit`, `note`, `prompt?role=R&provider=P`: the job that this role would get now, the settings of its machine, nothing stored); `questions` (list, `answer`); `accounts/{id}/pause`, `resume`; `machines/{id}/drain`, `resume`; `projects/{id}/pause`, `resume`, `order` (the waiting requests start in this order); `config/reload`; `flows/{hash}/activate`; `status`, `board`; `events`; `GET evidence/{sha256}` (the file as it was stored) |

Attached files have two more routes: a person sends one with `PUT attachments/{sha256}`, a worker reads it with
`GET attachments/{sha256}`.

Neither secret opens a route of the other. `GET /health` needs none. A call with `Origin`, or with a `Host` that is not configured, is
refused. A refusal is `{"error": {"code", "message", "fix"}}`. A worker may report only facts it can see, such as `git.merged`; an
approval or a check result sent as a fact is refused.

```python
with Coordinator(configuration, home) as coordinator:   # in a test; port 0 takes a free one
    print(coordinator.port)
```

## Configuration

`astronous.yaml`: `factory`, `projects`, `providers`, `accounts`, `machines`, `gates`, `flows`, `people`, and `rules.state`,
`rules.model_policy`, `rules.merge_train`. A reload refuses a broken file whole and keeps running work. A changed flow waits until a
person activates it, also across a restart.

## Limits

- A note (`requests/{id}/note`, at most 2,000 characters and 20 per request) is in the prompt of every agent ordered for the
  request afterwards, and reaches a running one as a message, which only counts if it reads its messages before it ends. An agent
  of its batch does not get it, nor do the requests it was split into.
- `fast_failures` is read from the flow of the request that just failed. A request that had already run out of tries before the
  account was paused stays with the person it went to. Answering the question does not resume the account.
- A job that was already queued on a machine when its owner took it back waits there; it does not move to another machine.
- While every machine of a pool is away, a job is tried again without end, about every 5 minutes, and no person is asked; `status` says why.
- The step after a merge runs at least once: when its machine disappears before reporting, it runs again elsewhere.
- The role of a reviewer does not reach `model_policy`: all reviewers of a project share one choice of model.
- A stronger round leaves its conversation behind when the `resume` of the adapter cannot change model or effort.
- `model_policy` gets no measured history yet, so its default matrix and rules decide. Accounts have no reserve for urgent work.
- Not produced yet: a deadline for messages. The observe mode of the engine is not wired.
- A ceiling is compared with the last reading, so agents that already run may pass it. A renewal nobody reads opens the account at the next
  place that becomes free, or within the `recheck` of the flow. A reading without a renewal time counts for one hour.
- An account nobody reads counts as unused beside one that is read. Declare `quota_reading` for all accounts of a provider or for none.
- A batch that fails on its base alone names nobody: its group is held until the base moves or a person runs
  `astronous resume project <name>`. One alert says so, with the last lines of the output, and `status` and `why` show it.
- Leftovers are remembered for one machine at a time; machines and accounts follow the flow of the first project that watches them.
- Journal and decisions are removed after 14 days, evidence 30 days after its work ended. Both are constants.
- A request may carry 20 attached files of up to 10 MiB each (`submit --attach`), stored by content hash in `attachments/`. They are not
  removed yet. An edit keeps them, and every slice of a split request gets them.
- Agents under the same system user can read the secret files. Run them as another user to make approvals proof.
