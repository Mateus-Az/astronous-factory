# Decisions

Short records of choices that shape the code. Each names where to see it. A record is changed by adding a newer one, not by
rewriting history in place.

## 1. The engine is a pure function

**Context.** A decision that reads the clock, a file or a model cannot be repeated, so nobody can tell why a request went where it did.
**Decision.** `decide(flow, state, facts, now)` takes everything as arguments, sorts its input, and calls no model (`engine/decide.py`).
**Consequence.** Every decision is stored with its input and can be decided again; `history.replay` compares the bytes and
`DECISION_VERSION` says when an answer may legitimately differ. The cost is that all facts must be collected before deciding.

## 2. A fact is known, absent or unknown

**Context.** "No verdict yet" and "the verdict service did not answer" lead to opposite actions. Treating both as "false" merges
good work with work nobody could check.
**Decision.** A fact has three states (`engine/facts.py`). Unknown never advances, rejects or cleans; every comparison with an absent
fact is false, `!=` included.
**Consequence.** A broken collector makes a subject wait with a stated reason instead of moving it. Flows must be written so that a
rule can wait for a fact.

## 3. Facts are bound to what they describe

**Context.** An approval of an old commit must not merge a new one.
**Decision.** A fact declares a binding: commit, round, stay, work item or episode. About anything else it is absent. `check_flow`
refuses a flow where the `job`, `verdicts`, `answers` or `delivery` collectors are unbound (`engine/flow_checks.py`).
**Consequence.** A new commit voids earlier gate results, verdicts and approvals without any code to clean them. A person's answer
is refused if the commit changed since the question was shown.

## 4. The flow is data, and its actions are a closed set

**Context.** Different projects need different gates, and a flow that needs code changes per project cannot be shared.
**Decision.** Stages, rules, facts and limits live in YAML (`engine/flows/default.yaml`). The engine may order twelve kinds of action
(`engine/actions.py`); a new gate, provider or machine is a job name, an offer or an adapter. `check_flow` refuses contradictions at load.
**Consequence.** A mistake in a flow appears when it loads, naming the stage and rule. A genuinely new kind of action is a code change.

## 5. A changed flow waits for a person

**Context.** A flow edit can remove a review or an approval, and a reload happens while requests are in flight.
**Decision.** A changed flow decides nothing until a person runs `activate` after `reload` showed the change (`engine/activation.py`);
meanwhile the `flow.problem` fact raises one alert. A flow with a `merge` rule that does not read a person's approval bound to the commit is
refused outright.
**Consequence.** Changing how work is approved always takes two deliberate steps. Old decisions replay with the flow they used.

## 6. An order has a unique key and is stored before it happens

**Context.** After a crash nobody knows whether "start the builder" ran, and a second builder on the same work wastes an account.
**Decision.** Every action key is `<subject>/<job>/e<stay>/<basis>/a<try>` (`engine/orders.py`). The coordinator stores decisions,
moves and jobs in one transaction and skips a key that exists (`coordinator/ledger.py`); a job waits unclaimed until its decision is on disk.
**Consequence.** Repeating a cycle never starts a second agent. A new try has a new number, so retries stay visible in the history.

## 7. One writer, SQLite, grouped commits

**Context.** Many threads writing one database cause contention, and an external database is a dependency for a tool that should start
with one command.
**Decision.** Commands from every thread are queued to one writer thread and committed in groups; a second thread copies the log to
disk; readers use their own connections (`coordinator/writer.py`, `database.py`). One failing command is undone alone.
**Consequence.** Ordering is simple and a heartbeat is a small write. Throughput is bounded by one thread and one disk; this is not
measured yet (see the limits in [ARCHITECTURE.md](ARCHITECTURE.md)).

## 8. One lease per machine, with a grace period

**Context.** A lease per agent would make 1,000 agents 1,000 writes per heartbeat. A machine that sleeps must not keep running work
that another machine will redo.
**Decision.** A heartbeat renews one lease for the whole machine (`coordinator/leases.py`). After the lease plus `lease_grace` the
engine orders `close_work`; only then may the job start elsewhere. The worker counts its own lease with `CLOCK_BOOTTIME` and stops its
jobs without it (`worker/lease.py`).
**Consequence.** A lost machine costs the lease time plus the grace before its work moves. A late answer carries an old token and is refused.

## 9. Workers observe; only the coordinator judges

**Context.** An agent or a compromised machine could claim that a gate passed or a person approved.
**Decision.** A worker may report a short list of facts, such as `git.merged` and leftovers (`coordinator/sync.py`). Verdicts, gate
results and answers are written only by the coordinator, from a result it parsed (`coordinator/results.py`) or from a person.
**Consequence.** A worker cannot move a request forward by lying about a check. Adding a new observable fact is a deliberate edit.

## 10. A failed check and a failed machine are different

**Context.** Sending good work to rework because a machine vanished wastes a round, and retrying a failing test forever wastes a machine.
**Decision.** A check that fails is a result and is counted by `reworks` (2). A machine, provider or output failure is counted by
`attempts` (3), retried with a delay that doubles from 60 s to 30 min; a provider that says when to return costs no attempt
(`engine/orders.py`, `coordinator/results.py`).
**Consequence.** After the budgets are spent the subject goes to `escalated` and asks a person; it never loops silently.

## 11. Git decides "merged", never an agent

**Context.** An agent can believe it merged, or a merge can be squashed away.
**Decision.** In `engine.state` no stage may list the `done` stage in `next`. A request is closed only when its branch has no commit
missing from the base and has work of its own (`engine/state/transitions.py`, `git.py`).
**Consequence.** "Merged" is a fact read from the repository. A squashed or rebased merge reads as not merged until that case is handled.

## 12. Configuration and secrets stay outside repositories

**Context.** An agent works inside a repository and can edit any file there, including a file that says what it may do.
**Decision.** `astronous.yaml` and two secrets (`worker`, `operator`) live in `$ASTRONOUS_HOME`, created with mode 0600 and never
replaced (`cli/scaffold.py`). Jobs receive only a short list of environment variables (`adapters/environment.py`).
**Consequence.** A project cannot change its own rules. Setting up a machine means creating the home directory there.
