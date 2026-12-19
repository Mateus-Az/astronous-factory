# worker

Package `astronous.worker`. The program of each machine. It asks the coordinator for work that fits in what is free, runs it through
`adapters`, and returns results, evidence and observations in one grouped heartbeat. It does not choose work, judge it or decide what comes
next, and the coordinator never connects to it.

```sh
astronous worker machine-a --url http://127.0.0.1:7410 --secret ~/.astronous/secrets/worker
```

Everything else comes from the coordinator when the worker joins: capacity, what must stay free, `wrap`, adapters and the homes of the
enabled accounts. In code: `astronous.worker.service.run(WorkerSettings(machine, url, secret_file, home), stop)`.

The exception is what belongs to the machine: when it starts, the worker reads `config/loop_guard.yaml`,
[`config/output_digest.yaml`](output_digest.md) and [`config/secrets_gate.yaml`](secrets_gate.md) of its home. A wrong value
stops it with a message that names the file; a change to one of them needs a restart.

## How it works

1. **Free capacity.** For each resource, the smaller of `capacity - uses of the jobs held` and `measured - keep_free`. Free processor time,
   memory and disk are measured with a fixed number of small reads. Below `keep_free` nothing is claimed. Other resources, such as `gpu`,
   count only by what is declared. What the owner keeps (`hold`) is not offered: `hold.py` runs the declared programs every 15 seconds, and
   until the first answer everything they name counts as kept.
2. **Three connections.** One waits for work, one sends the heartbeat, one sends evidence. A long wait or a large file never delays a
   heartbeat. A result that ends between heartbeats is sent after 10 ms, together with the others that ended by then.
3. **The lease.** It counts from the moment the last accepted heartbeat was *sent*, on a clock that also runs while the machine sleeps. When
   it ends without an answer, the worker stops all its work, because the same work may start elsewhere. Nothing starts without a lease.
4. **Restart.** Jobs go on while the worker is away. The next worker finds them, reports their real exit code, and starts nothing that the
   coordinator has not confirmed.
5. **Results wait on disk** until they are accepted, after their evidence is stored, and 10 minutes more for a coordinator that lost its last
   seconds.

## Kinds of job

| Kind | What it does | Answer |
|---|---|---|
| `agent` | Own tree at `start_commit`, prompt from `quality.roles`, verdict read from `$ASTRONOUS_OUTPUT` | Delivered commit, question or verdict |
| `command` | Runs the steps and collects `files` for every variant; on a gate, names the [required tests](precheck.md#in-the-running-factory) to them | Passed or failed, with the shortened output of each step |
| `assemble` | Stacks the members on the base with `merge_train`, then pushes | Batch commit, or the members that do not fit |
| `isolate` | Repeats the steps on parts of the stack, the base included | `found`, `base_broken` or `inconclusive` |
| `merge` | Moves the target branch from `expected_base` to the approved commit, or not at all | `merged` or `base_moved` |
| `clean_up` | Removes the finished folders of the subject on this machine | How many |

`status: finished` means that there is an answer, even when it is "no" (`cause: exit`). `failed` means that this attempt gave none. `launch`
also covers a machine that could not do its part, such as a Git remote that is away, or a step that ends with an exit code its gate lists
under `unavailable`.

A machine without room for a working copy (the pool has no place left, or the disk is full) also answers `launch`, with a `not_before_s`
of 5 minutes: not now. A failure of Git or of a program carries no wait, also when its message says that the disk is full.

A job with `pool_machine` runs its steps for a machine that only they can reach, and tells them its name and the name of the run. When a
step says that this machine is `unavailable`, the worker waits 10 seconds and runs all steps once more, in a fresh copy below `again/`.
A second such end answers `launch` with `pool_machine_away` and a `not_before_s` of 5 minutes. The worker opens no connection itself.

- Text on the screen is never an answer. A builder that says `READY` without a new commit, a verdict about another commit, or a variant
  without new evidence is `invalid_output`. A file that came with the commit is not evidence.
- The files attached to a request are downloaded into `attachments/` of the folder of each agent job, read-only, checked against their
  hash, and named in the prompt as data. The agent may read that folder; command jobs do not get the files.
- An agent also receives the rules and skills a person wrote ([rulebook](rulebook.md)), read from this machine. After the steps of `gate`
  pass, the rules that block are checked on the change: a broken one fails the gate with its file, line and text, and one without an
  answer is `invalid_output`, so it is tried again and the work does not go back.
- A project with `workspace` takes every copy from the pool of [workspaces](workspaces.md), where copies share their content on disk, and
  gives it back when the job ends. Any other project gets a plain checkout per job.
- With `settle_reviews` of [findings](findings.md) on, each finding of a reviewer is proven again in copies of the commit and its base, and
  only what holds goes back. A machine that cannot check it fails the attempt, not the work.
- With `sandbox` on its machine, every command runs inside [sandbox](sandbox.md); the report and the results of the steps are written
  outside, where the job cannot change them. Every result has `sandbox.level`, and it is `none` without one.
- The worker pushes, never the agent, to `astronous/<request>/<token>`, after `secrets_gate` read every commit. A builder that ends early has
  its commits pushed too, so that another machine can continue.
- A role that judges pictures receives the evidence that finished jobs left on its commit, such as those of `preview`. The worker fetches
  each file from the coordinator into `outbox/evidence/<sha256>.<extension>` before the agent starts, and the prompt names those paths.
- A session resumes in the tree where it worked, only for the same account, and reads only
  [what changed](context_pack.md). Elsewhere the work starts again from the pushed commit.

## Preview of a prompt

`astronous prompt REQUEST --role ROLE` asks the coordinator for the job of that role (the stored one when it is ordered, otherwise one built
the same way and not stored) and writes its prompt here with the code of an agent job. No agent starts. It works in a folder below
`$ASTRONOUS_HOME/preview` that it removes; only a copy of the repository stays there. Run it on the computer of the worker, with its home:
rules, roles and sessions are read from it, and `astronous.yaml` there must name the coordinator.

The text is the prompt file of the job, except the random data marker and, while no job is ordered, the name of the job folder.
`--sizes` splits its bytes into `role`, `request`, `change`, `rules`, `skills`, `lessons`, `messages`, `pack` and `dependencies`.

- A project with `workspace` gets a plain checkout here: the path of the tree differs, and what preparing its copy would report is missing.
- What changes before the job starts (a note, a lesson, the base, the account that is free) changes the prompt too.

## Observations

Sent when they change: `project/<project>/base.commit`, with `base.files` when it moved, `<subject>/git.merged` (by Git, never by a claim) and `<subject>/leftovers.proven`.
`<subject>/agent.advice` comes from `loop_guard`, at most once every 4 minutes for each builder. Messages go to the folder of the job; the
prompt tells the agent how to read them, and the receipt goes back. The command names this installation itself, so it needs no variable of
the agent and works from a checkout too. The worker tries it first, in the same sandbox; where it fails the prompt leaves it out.

For an adapter whose [`allowed_commands`](adapters.md) does not cover those commands, the files replace them. The chosen skills are written
under `outbox/skills/NAME/` of the job and each message as `outbox/messages/plain/ID.txt`, and the prompt names the paths. A conversation
that goes on gets the rules and skills again, because the paths are new.

The quota of each account goes with the heartbeat, from the program that its adapter declares (`quota.py`, at most once per `every` and
account) and from what the agents say. Every machine of an account asks for itself.

## Files

Under `$ASTRONOUS_HOME/worker/<machine>/`: `work/` (one folder per job), `spool/`, `repositories/` (one local copy per remote), `sessions/`,
`loop_guard/`, `lease.json`, `settings.json` and `worker.lock`. The folder of an agent stays until `clean_up`; the others go when the job ends.

## Limits

- On Windows an attachment gets another name when its own cannot be a file there or differs from another only in case, and an agent or a
  command that is stopped ends at once ([Windows audit](../WINDOWS_AUDIT.md)).
- A message read as a file sends no receipt, so the coordinator keeps it as unread. An agent that reads skills as files cannot run
  their scripts.
- If the worker dies and is not started again, its agents outlive the lease. Their results are refused, and they cannot write a branch of
  another attempt, but they spend quota. Run the worker under a service manager that restarts it.
- `memory` is inferred: a SIGKILL the worker did not send, on a machine whose `wrap` limits memory.
- `agent.advice` sees only whether the tree changes; tool calls are not read from the events of an agent.
- `clean_up` does not remove remote branches, local copies of repositories or processes of other programs.
- Uncommitted changes are not delivered. Submodules and Git LFS files are not fetched.
- The measurements are of the whole machine. Inside a container with its own limits, declare those limits as `capacity`.
