# usage
Measures tokens, working minutes and quota per task, model and account from local logs, and forecasts when
each quota window reaches its ceiling. It only reads logs; it never calls a model or the network.

## How it decides
- **Runs.** Calls of one task, session, model and effort become a run. A response id written many times
  counts once (the last line wins). A silence over `idle_gap_seconds` is not working time.
- **Cost.** Optional. Rates come from `prices` by longest model-name prefix. A missing rate is never zero:
  those tokens are counted in `unpriced_tokens` and the run is `cost_partial`. The long-context tier applies per call.
- **Quota share.** The rise between two readings of an account is split among the runs active in between,
  by fresh tokens. Readings from different cycles are never compared.
- **Forecast.** Pace is the recent series of the current cycle, else the average since the window opened. The hours to the
  ceiling and to the renewal both count from now.
  Status: `exhausted` (at the ceiling), `critical` (ceiling within `critical_hours`, or fewer than
  `critical_runs` typical runs left), `watch` (ceiling before renewal), `ok`, `unknown` (no reading, no pace,
  or renewed since the last reading; never read as "spent").
- **Use order.** Roomy accounts first, the one renewing soonest at the head, then low-headroom, then unknown.
- **Same facts, same answer.** Readings taken at the same moment, runs that start together and groups with equal tokens are
  ordered by their content, never by the order they arrived. A clock that goes back never gives a negative age.
- **Bad input.** A number that is NaN, infinite or too large for a float is no date, no count and no quota reading; the line
  is skipped, not the collection. A log that cannot be read stops the collection with its path. A record with a wrong type,
  a negative or non-finite price, or an `expected` entry that is not `provider:account` is refused when it is loaded.
- **Several writers.** `collect` and `record` read, merge and write the store under one lock, so two running at once keep both updates.

## In the running factory
The workers read the quota of each account when its adapter declares
[`quota_reading`](adapters.md#reading-the-quota). The coordinator keeps the last reading of each window and gives new work to the account with the
most room below its ceiling (`limits.week: 85%`). For `status` it also keeps a row each time the share or the quota cycle
changes, for 14 days, and lets `forecast` tell the pace from the last 6 hours, where a share without a new row was held, or else,
with the `length` of the window, from its average. This needs no file below: the
logs, prices and the stores of this page serve the command and the panel. Without them the cost page of the panel
[counts the tokens in the database](coordinator.md), with no price.

## Configuration
`$ASTRONOUS_HOME/config/usage.yaml` over `defaults.yaml` (next to the code). One source reads one log layout:

```yaml
sources:
  - provider: agent-a
    root: ~/.agent-a/logs
    glob: "*/*.jsonl"
    account: {pattern: "^([^/]+)/", default: main}   # group 1 of the path below root
    task: {field: dir, pattern: "([^/]+)$"}           # group 1 of a value read below
    records:
      where: {kind: reply}
      time: at                                        # epoch seconds or ISO 8601
      id: reply.id
      fields: {model: reply.model, dir: cwd, input: reply.in, output: reply.out}
prices: {model-a: {input: 3, output: 15, cache_read: 0.3}}   # USD per million tokens
quota: {ceilings: {"agent-a": 85}, expected: ["agent-a:main"]}
```

Also: `context` (lines that set model or effort for later lines), `cumulative` and `input_includes_cache` on
records, `quota.windows` (with `when` to name a window by its length), and no `time` when lines carry none (file time is used).

## API and command line
`build_runs`, `merge_runs`, `forecast`, `use_order`, `summarize`, `estimate`, `load_settings`, `main(argv)`.
`python3 -m astronous.routing.usage [--config FILE] [--now EPOCH] collect|record|summary|forecast|estimate` prints JSON (`p75` is the nearest rank); exit 0, 1 (bad input) or 2 (`forecast
--fail-on-critical` found a critical or exhausted account). State: `$ASTRONOUS_HOME/usage/`.

## Limits
- Only line-delimited JSON logs; a changed file is read whole (LIMIT: no per-file offset; add one at tens of GB).
- Cache writes are one counter, not split by lifetime; the quota share per run is an estimate.
