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
   Builders share no area. The first builder of a request also needs room in `limit/open_requests:<project>`, when that fact is given; the
   action says so in `holds`, which the request keeps after the job ends. At equal priority a request that started goes first. When
   one item of an `each` rule has no tries left, the places of the others are free again.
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
stage can be reached, a move to the same stage, a move back from a `landed` stage, and a rule, `always` included, that leaves the
escalation stage without a person's answer.

**After the merge.** A stage with `landed: true` says that the work is on its target. Nothing leads back from it, the count of moves stops
there, and no other batch waits for it. In the packaged flow a merged batch enters `after` when its project names that gate, and
`unfinished` when its tries are spent and a person has to say what to do. The fact `<job>.declared` tells whether the project names a gate for a
job, and a flow that reads it makes that gate optional.

**Pictures of one request.** A request whose project names a gate for `preview` passes from `gate` to the stage `preview`. There that
gate runs on the request's own commit, and its files go to the reviewers with the diff. When it fails, the request goes back to its builder
(`rework`), not to a batch. A project that names no such gate goes from `gate` straight to `review`, as before.

`check_moves(flow, settings)` compares the flow with the moves `engine.state` allows.
A changed file does nothing until a person activates it (`astronous activate`); meanwhile `flow.problem` alerts once.

## Running it

The engine only decides. The coordinator is the one that runs it: `coordinator/cycle.py` collects the facts and calls `decide`,
`ledger.py` stores the record, the moves and the orders in one transaction, and `replay.py` decides again from what was stored.

```python
flow = load_flow(DEFAULT_FLOW)                    # ConfigError names the stage and the rule
keys = required_facts(flow, subject)              # what to collect before deciding
actions = decide(flow, State((subject,)), facts, now)
```

- **Facts.** Keys are `<kind>/<id>/<fact>`, `offers/<job>/<profile>` (a list of `{id, machine, account, uses}`, best first; one with
  a later `opens_at` is passed over until then) and
  `limit/<resource>`. `basis` is the commit, `r<round>`, `e<entry>`, a work key or an episode id; `evidence` names a verdict file.
- **Records.** `records.encode` gives the same bytes for the same values, and `decode_state` and `decode_facts` read them back, so a
  stored decision can be repeated and compared.
- **When to look again.** `schedule.Schedule` keeps who is due: a changed fact wakes its readers, a time wakes its waits. A cycle looks only
  at subjects that are due, so its cost follows what changed and not the total.

## Limits

- The default times, 40 moves and 500 subjects per cycle are starting values to calibrate in observe mode.
- Areas match by exact name: `ui` does not block `ui/menu`.
- A machine that sleeps past its lease may wake with an old agent for a moment; its answer is still refused.
