# engine

Package `astronous.engine`. Turns a declared flow, the stored state and observed facts into the next actions, and explains every one.
It never builds, reviews, tests or merges, and never calls a language model: it says who must. Request state is in `engine.state`.

## How it decides

`decide(flow, state, facts, now) -> list[Action]` is pure. It sorts its input, so shuffled input gives the same actions.

1. **A fact is known, absent or unknown.** Absent means somebody looked; unknown means nobody could. Unknown never advances, rejects
   or cleans. Every comparison with an absent fact is false, `!=` included.
2. **A fact is bound to what it describes**: a commit, round, stay in the stage (`entry`), work or episode. About another one it is
   absent, so a new commit or a moved base voids old verdicts and approvals.
3. **The first true rule wins**: `always` rules, then the rules of the stage. An unknown `always` rule is skipped; an unknown stage
   rule waits and names the fact. Something watched, such as a machine, applies every true rule, once per episode.
4. **Every subject gets an answer**: actions, or a `wait` with a reason, a time and the facts that wake it. After the deadline,
   `on_exhausted` moves the subject or alerts once. Work still running one `lease_grace` after that is also told to a person.
5. **Two budgets.** `attempts` counts tries of one job in one stay and waits longer each time; a provider that says when to come back
   costs none, unless that time is already past. `reworks` counts returns caused by the work itself.
6. **Work ends before its stage does.** Leaving asks open work to stop, and the move follows. A merge is never interrupted.
7. **Places are reserved while deciding.** An offer lists what it uses, and one that does not is never taken. An unknown limit counts as 0.
   Builders share no area. When one item of an `each` rule has no tries left, the places of the others are free again.
8. **People approve.** A flow with a `merge` rule that does not read `[approval.answer, ==, approve]`, answered by a person about
   that commit, is refused at load. No action enables an account or spends money; they only ask.

## Configuration

`flows/default.yaml` is the public flow, with a comment on each key. A rule:

```yaml
- {id: R13, when: [[gate.result, ==, failed]], to: rework}
- {id: R16, when: [[gate.result, absent]], do: run, job: gate}
- {id: R17, when: [[review.missing, "!=", []]], do: start_agent, job: reviewer, each: review.missing}
```

Operators: `==  "!="  <  ">"  in  absent`, joined by "and"; "or" is a second rule. Durations: `90s`, `30m`, `4h`, `2d`.
`check_flow` refuses a contradictory flow, naming the stage and the rule: among others a repeated key, a stage from which no ended
stage can be reached, a move to the same stage, and a rule, `always` included, that leaves the escalation stage without a person's answer.
`check_moves(flow, settings)` compares the flow with the moves `engine.state` allows.
A changed file does nothing until a person activates it (`activation.activate`); meanwhile `flow.problem` alerts once.

## Running it

```python
journal = SqliteJournal(connection, active=frozenset())  # observe: decides and records, performs nothing
runner = Runner(flow, journal, Ports(subjects, collectors, executors, movers, mask), system_clock)
runner.cycle()                       # settle, collect, decide, record, perform
runner.report(outcome)               # a worker finished; False when the order is no longer open
runner.changed(["request/r-1/gate.result"]); runner.wake(["request/r-2"]); runner.renew("machine-a", lease_until)
```

- **Ports** (`ports.py`): `SubjectSource` loads subjects, a `Collector` reads facts, an `Executor` makes one kind of action true.
  `find` answers whether it already happened. `perform` raises an `AstronousError` only when nothing happened. Work that goes on
  returns `started` with its lease. An outcome names in `touched` the other subjects it changed, such as the members of a batch.
- **Facts.** Keys are `<kind>/<id>/<fact>`, `offers/<job>/<profile>` (a list of `{id, machine, account, uses}`, best first) and
  `limit/<resource>`. `basis` is the commit, `r<round>`, `e<entry>`, a work key or an episode id; `evidence` names a verdict file.
- **Never two agents.** An order has a unique key, is written before it is performed, and holds its slot until it ends. After a crash
  each unconfirmed order goes to `find` first. A lost worker is replaced only after its lease plus `lease_grace`, and a late answer
  with the old key is refused. An order that waited is dropped if its subject moved or somebody asked to stop it meanwhile.
- **Never on old proof.** A merge, a clean-up or the end of a lost worker that was interrupted is not repeated from the record: the
  rule is read again, with the approval, the base, the owner and the lease of now.
- **Messages are insisted on.** A question, notice, alert or stop that fails is tried again every `retry_first` until it is delivered.
- **The clock may be set back.** Waits are looked at again, and facts and failures dated far ahead do not hold anything. A lease keeps
  its date, so a lost worker is noticed later, never earlier.
- **Activate by steps.** Each kind in `active` really happens; the others are only recorded. A good order: `alert`, `notify`, `move`,
  `clean_up`, `stop_work` and `run`, `start_agent`, `create_batch` and `ask_person`, `merge`.
- **Explain.** `history.explain(connection, "request/r-1")` lists rules, reasons, facts and outcomes.
  `history.replay(connection, cycle)` decides again from the record, with the flow it used, and compares the bytes.

`RequestMover` moves requests through `state.tracker`; a move about an older commit or stay is `stale` and changes nothing.

## Cost

A cycle looks only at subjects that are due: a changed fact wakes its readers, and a free place wakes the first candidates, a few per
cycle until somebody takes it. A heartbeat is one write per machine. A cycle that brings nothing new writes nothing.

## Limits

- The runner uses one thread and one flow. Hold an exclusive lock on the home while it exists; the runner does not take it,
  and two runners on one database can launch the same order twice.
- Batches and watched things need a `SubjectSource` and a mover from outside; only requests have theirs here.
- The default times, 40 moves and 500 subjects per cycle are starting values to calibrate in observe mode.
- Areas match by exact name: `ui` does not block `ui/menu`.
- The journal is never pruned.
- A machine that sleeps past its lease may wake with an old agent for a moment; its answer is still refused.
