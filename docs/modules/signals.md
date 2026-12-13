# signals

Package `astronous.observability.signals`. Turns facts from outside the factory (a failed build on the main branch, an error group
from an error tracker, a metric over its budget, a scheduled check) into **at most one open request per cause**. The same cause
again adds to that request; a cause that returns after its request closed opens a new one marked as a regression; a limit stops
floods. It sends requests to a port (a sink) and decides nothing with a language model.

## In the running factory

Name a source in `$ASTRONOUS_HOME/config/signals.yaml` and `astronous start` reads it: each cause becomes a request, with no person in
between, and goes through the same checks and the same approval as any other. Without sources the coordinator only looks, once a
minute, for what `astronous signals ingest` left, for example from a build server. The file is read at the start, and a mistake in it
stops the start.

- A request whose cause is gone is cancelled, unless it is already in a batch.
- A cause is closed when its request is merged. Seen again after that, it opens a regression.
- A request that a person cancelled does not come back while its cause stays. `astronous signals close REQUEST_ID` allows it again.
- A full queue leaves the rest in the outbox. A project that does not exist is reported in the log and dropped.
- A cause seen again is counted in `astronous signals status` and not told to the request.

## Five minutes

Work in an empty folder. State lives under `$ASTRONOUS_HOME/signals`.

```sh
export ASTRONOUS_HOME=$PWD/home
mkdir -p "$ASTRONOUS_HOME/config"
cat > facts.json <<'JSON'
[{"project": "web-shop", "kind": "build_failure", "key": "main/unit-tests",
  "title": "Build failed on main", "detail": "3 unit tests fail", "severity": "high"}]
JSON
python -m astronous.observability.signals ingest facts.json
```

```text
"opened": [
"sig-01578c123b50-1"
```

The same fact again is the same cause: nothing new opens, and the occurrence is counted.

```sh
python -m astronous.observability.signals ingest facts.json
python -m astronous.observability.signals status
```

```text
"opened": []
"occurrences": 2
"request_id": "sig-01578c123b50-1"
```

The request waits in the outbox, one file per operation, named by its stable id. The coordinator takes it from there.

```sh
ls "$ASTRONOUS_HOME/signals/outbox"
```

```text
sig-01578c123b50-1.json
```

When the request is done, close it. If the cause comes back, the new request says so.

```sh
python -m astronous.observability.signals close sig-01578c123b50-1
python -m astronous.observability.signals ingest facts.json
python -m astronous.observability.signals status
```

```text
"closed": [
"sig-01578c123b50-1"
"opened": [
"regressions": 1
```

Now read facts from a program on a schedule. Any program that prints JSON is a source, and a measurement can have a budget.

```sh
cat > "$ASTRONOUS_HOME/config/signals.yaml" <<'YAML'
sources:
  - name: tracker
    type: command
    argv: [python, -c, "print('[{\"project\": \"web-shop\", \"kind\": \"error_group\", \"key\": \"g1\", \"title\": \"TypeError in checkout\"}, {\"project\": \"web-shop\", \"metric\": \"build_s\", \"samples\": [150, 151, 149]}]')"]
    every_s: 300
budgets:
  web-shop:
    build_s: {limit: 100, unit: s}
YAML
python -m astronous.observability.signals poll
```

```text
"opened": [
"errors": []
```

## Facts

A source prints a JSON list, an object with `facts`, or one object per line.

| Field | Meaning |
|---|---|
| `project`, `kind` | lowercase names (`web-shop`, `build_failure`, `error_group`, `budget`, `scheduled_check`) |
| `key` | what identifies the cause inside the kind: a branch and job, an error fingerprint, a metric name |
| `title`, `detail` | what a person reads; cut at 200 and 4,000 characters, control characters removed |
| `severity` | `low`, `medium` (default), `high`, `critical`; sets the request priority and who is held last in a flood |
| `count` | occurrences the fact stands for (default 1) |
| `time` | seconds since the epoch (default: the moment of the read) |
| `resolved` | `true` when the source says the cause is gone; closes the open request |

The cause is `project/kind/key`. An entry that is not valid is counted in `skipped`, never guessed. An entry with `samples` is a
measurement (see Budgets).

## How it decides

1. Facts of one cause in one batch fold into one: counts add, the latest wording wins, severity is the highest, and a problem beats
   a resolution at the same time. The result does not depend on the order of the facts.
2. No case, or a closed one, and the fact is a problem: open a request. A closed case opens with `regression: true`, the title
   starts with `Regression:` and `previous_request_id` names the earlier request.
3. An open case: count the occurrence and tell the request at most once per `add_interval_s` (`add` operation).
4. A resolved fact closes an open case (`close` operation); for anything else it is ignored.
5. Floods: at most `max_opens_per_window` new requests per `window_s` and `max_open` open at once. The rest are `held`, most severe
   kept first, and come back next cycle because sources repeat what is still true. Open cases are counted once per batch; a
   closing frees a slot for a later cause of the same batch but leaves its opening in the window count.
6. The request id is `sig-<hash of the cause>-<generation>` and the id of an operation never depends on the clock, so a cycle that
   crashed after sending and before saving repeats the same files instead of opening a second request.

## Budgets

`budgets: {<project>: {<metric>: {limit, direction, unit, noise_sigmas, min_noise_ratio, regression_ratio}}}`. A measurement is
`{"project": ..., "metric": ..., "samples": [...]}` (up to 1,000 numbers). The median of the samples is compared with:

- the limit: `over` only when it is worse than the limit by more than the **noise margin**, `borderline` (no fact) when it is past
  the limit but inside the margin;
- the baseline, the median of the last 30 good values: `regressed` when it is worse by more than the margin and
  `regression_ratio` (default 10 %), even under the limit.

The margin is the larger of `min_noise_ratio` (5 %) of the limit and `noise_sigmas` (3) times the spread (median absolute
deviation) of baseline and samples. A noisy metric widens its own margin. Only a good value joins the baseline, so a slow drift
cannot teach the budget that slow is normal. `direction: min` is for throughput, where lower is worse. A good value emits a
resolved fact, which closes the open request of that metric.

## Sources and sinks

A source is anything with `name`, `every_s` and `read() -> str`. Shipped: `command` (`argv` list, no shell, own process group, killed
at `timeout_s` or `max_source_bytes`) and `file` (a file another program updates; missing means none). A source that fails is
reported in `errors` and tried again next cycle while the others still count. `every_s` makes a scheduled check: the source is read
only when that long has passed since its last good read.

A sink is anything with `send(operation)` that is safe to call twice with the same `id`. Shipped: the outbox, `outbox/<id>.json`
written atomically, refusing more than `outbox_max_files` files nobody took.

## Configuration

Layers, later wins: `defaults.yaml`, `$ASTRONOUS_HOME/config/signals.yaml`. Unknown keys are refused.

| Key | Default | Meaning |
|---|---|---|
| `max_opens_per_window`, `window_s` | 10, 3600 | new requests allowed per window |
| `max_open` | 200 | open requests at once |
| `max_cases` | 20000 | cases kept; the oldest closed ones go first, so a very old cause is no longer a regression |
| `add_interval_s` | 600 | least time between notes on an open request |
| `max_facts`, `max_source_bytes`, `source_timeout_s` | 5000, 1,000,000, 60 | bounds on one source |
| `outbox_max_files` | 5000 | operations waiting for the consumer |
| `sources`, `budgets` | empty | see above |

## Command line

`python -m astronous.observability.signals [--state-dir DIR] poll | ingest FILE|- | close REQUEST_ID | status`. Every command prints
JSON. Exit 2: bad input or configuration. Exit 3: a source failed, the rest ran.

## Limits

- The ledger is one JSON file under a lock; it is read and written whole each cycle (20,000 cases is about 10 MB).
- A held cause is not stored; a source that reports a fact only once loses it while the flood limit holds.
- A cause forgotten after `max_cases` closed cases returns as a new request, not a regression.
- Nothing here decides when a request is done; the owner of the flow calls `close` when it reaches `main`.
