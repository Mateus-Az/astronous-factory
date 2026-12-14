# metrics

Shows where time goes, which stage holds work back now, and how long the rest will take, with a range. Package
`astronous.observability.metrics`. No language model, no network, no background process.

## How it decides
1. **Records.** One JSON file per work item (`items_glob`) and, optionally, per integration batch (`batches_glob`). An unreadable
   file, a record without id or an impossible stay goes to `warnings` or `discarded`; the run goes on. A repeated stay counts
   once, and the order of the stays in a file never changes the result. A file nested too deep is a warning like any bad file. Rehearsal records are left out unless asked for.
2. **Where time goes.** A cycle runs from the first entry into `start_stage` to `done_stage`. Its time is split into
   `work_first_round`, `waiting` (`waiting_stages`) and `rework` (everything after the first return); the split adds to 100%.
3. **Failures stay in.** Returned and stuck items count in `first_pass_pct`, `rework_pct`, `mean_rounds` and the stage table.
4. **Bottleneck.** Per stage that holds items now: time already spent beyond the usual (median) stay, raised when the recent p75
   is worse. Items that have not left count, so a stalled stage shows before anything finishes there. Fewer than `min_samples`
   past stays means no baseline, and it says so.
5. **Forecast.** Remaining time comes from finished items that went through the same stage (rework included), narrowed to the
   same `forecast_label` value when there are enough, minus time already spent in the stage. A queue is simulated with a fixed
   seed. Fewer than `min_samples` cases is `low` confidence; none gives `null` bounds.
6. **Compare.** `improved` or `worsened` only with `min_samples` on both sides of the cut and a median shift above half the
   earlier interquartile range; otherwise `inconclusive`.

## Configuration
`$ASTRONOUS_HOME/config/metrics.yaml` over the bundled `defaults.yaml`, which shows every key. Stage names are free text.

```yaml
stages: [todo, doing, check, waiting-for-owner]
start_stage: doing
done_stage: shipped
waiting_stages: [todo, waiting-for-owner]
rework_stages: []
return_outcomes: [todo]
min_samples: 5
```

The defaults read what the factory writes: the requests of `engine.state` (`history: [{source, to, at}]`, `risk`) and the closed batches
of `merge_train` (`{state, updated_at, branches: [{id}], ejections: [{id}], seconds: {test: 300}}`), times in epoch seconds. Records of
another system may give stays instead of moves, and labels: `{id, stage, since, round, labels: {risk: high}, rehearsal, delivered_at,
history: [{stage, start, end, outcome}]}`. The state does not say when a request was created, so its first stay is not measured.

## API and command line
```python
summary = build_summary(select(load_records(root, settings), Selection()), settings, now, window_hours=24)
```

`python -m astronous.observability.metrics {summary,bottleneck,forecast,compare} [--root DIR] [--now EPOCH] [--window-hours H|all]
[--label KEY=VALUE] [--include-rehearsal] [--json]`. `summary` also writes `summary.json` (atomic) unless `--no-write`;
`forecast` takes one of `--item ID`, `--stage NAME`, `--queue N [--slots K]`; `compare` needs `--cut EPOCH|ISO` (a date without a zone is UTC). The window, `--now` and `--cut` must be finite numbers or dates, and `--slots` at least 1. Exit: 0 done, 1 refused.

## Limits
- Every run reads every record: 10,000 items take about 0.5 s and 56 MB. Lift it with an incremental index if records pass
  100,000.
- The forecast assumes the future looks like the window it learns from; after a change in the factory use a window or `compare`.
