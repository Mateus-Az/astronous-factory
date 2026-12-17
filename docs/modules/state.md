# state

Package `astronous.engine.state`. Keeps one record per request and allows only valid moves between stages. It does not choose the next
move (the flow does), does not start or stop agents, and only reads Git.

## How it decides

0. **Parking.** `backlog` sits before `queue`: only a person puts a request there (`hold`) and takes it out (`release`); it counts neither as started work nor against `limits.queued_requests`.
1. **Moves.** A request goes only to a stage listed in `next`. A return or a cancellation needs a reason.
2. **Merged is proved.** No `next` can list the `done` stage. The branch must have no commit missing from the base, and work of its own:
   a branch that was never used, that only moved forward to the base, or that only merged the base into itself, is not merged.
3. **Evidence.** The moves in `verdict_for` need a JSON verdict written after the stage began, about the current commit. Every
   execution of the stage must have finished. A new commit after the check sends the request back to `verification`.
4. **Rework and machine failure are counted apart.** Past `max_reworks` returns, or `max_infrastructure_failures` failures in a row in one
   role, the request waits for a person. A machine failure counts no return; the wait before the next try doubles.
5. **Recovery.** An execution whose worker is gone becomes `lost`, and files written before the recovery are drafts. `recover` returns the
   session and worktree to reopen, once, even when two callers recover at the same time. `reconcile` finishes a close that a crash
   interrupted, and leaves for the next call a request whose commit another writer changed meanwhile.
6. **Open work.** Merged commits do not close a request that is still being built, or that was returned and not fixed. The commit that
   was returned counts for nothing in the next round, even when it is merged later: the fix needs a new commit.

This is the one evidence format of the factory. Every producer names the work it judged, `"commit": "…"` for one request or
`"commits": {"request-id": "…"}` for a batch, and gives an answer:

| Producer | Answer |
|---|---|
| A check: `precheck`, `visual_check`, a tested batch | `"passed": true`, and its own word for it when it has one |
| A reviewer, in the words of `quality/roles` | `"verdict": "APPROVE"`. `CHANGES` is a blocking defect, so no reason makes it pass |

`"round": 1` is optional; a wrong one is refused. `accepted_verdicts` lists the favorable words; a file whose `passed` and `verdict`
contradict each other is refused.

## Configuration

`state.yaml` in the package has every key, with comments. Override top-level keys in `$ASTRONOUS_HOME/config/state.yaml`. Stage names are
free: `roles` says which stage plays each part. `stages` and `roles` are replaced whole.

```yaml
repository: ~/code/web-shop
base_ref: origin/main
branch_template: "work/{id}"      # short name of a local or remote branch
max_parallel: 200
```

## API

`python3 -m astronous.engine.state create|move|start|finish|fail|show|recover|reconcile|queue|check-merged` prints JSON and exits with 0,
or 1 when something was refused. Records live in `$ASTRONOUS_HOME/state/requests/`, in `open/` and `closed/`.

In code, `Tracker(settings, RequestStore(root), clock, is_alive)` has the same operations. `is_alive(handle)` answers for any kind of
worker: a local process, or a lease held by another machine. `transitions`, `executions` and `queue` are pure and work with another store.

## Limits

- If the clock is set back, a stage entered before that refuses evidence until the clock catches up; the next stage starts clean.
- A request in a stage that the configuration no longer has is reported and left as it is until the stage is back.
- Replacement objects and grafts of the clone are ignored, so they cannot prove a merge.
- A squashed or rebased merge reads as not merged. A commit reverted in the base still reads as merged.
- Git is read from the local clone: fetch first. It needs Git 2.41 or newer. A stale clone errs towards "not merged".
- Recovery also voids verdicts already finished in that stage.
- The command line finds processes through `/proc`, so `start` works on Linux only.
- `max_parallel` only marks requests as `no_slot` in the queue; it does not refuse a start.
- A quiet `reconcile` runs two Git processes per repository and checks the file date of every open request.
