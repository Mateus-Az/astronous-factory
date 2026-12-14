# loop_guard

Package `astronous.safety.loop_guard`. Watches the finished tool calls of an agent and says when it repeats itself or makes no
progress. It only advises (`follow`, `warn`, `block`, `interrupt`, `escalate`, `halt`); the caller acts.

## How it decides
Each agent (`task`, `session`, optional `agent`) keeps a window of its last steps, stored as signatures. Dates, clocks, durations,
process ids, hashes and line numbers are removed first, so a failure that only changes time looks the same. The strictest of five
rules wins:

1. **Same call, same result.** A call (tool, arguments, directory) repeated `repeat_limit` times (`read_repeat_limit` for read
   tools) with equal results and no edit between them. With the next call announced (`precheck`) it is `block`; otherwise `warn`,
   then `interrupt` after `interrupt_margin` more. A falling count ("3 failures", "2 failures") is progress. Waiting calls get
   `waiting_multiplier` times the limit and never interrupt.
2. **Same error in a row.** `error_limit` failures with one error, whatever the command: `warn`, then `interrupt`, then `escalate`
   if it persists. Edits and reads between failures do not break the run; a success or a different error does.
3. **No change.** The worktree fingerprint (git HEAD, status, file stamps, `notes_files`) is equal for `stall_steps` steps or
   `stall_minutes` minutes: `warn`, `interrupt` at double. Skipped for read-only agents and while waiting on a queue.
4. **Worktree deleted** after it was seen: `interrupt`.
5. **Resumptions.** The same error ended `cycle_limit` resumptions of one task within `cycle_validity_hours`: `halt`.

## Configuration

Defaults are in `defaults.yaml`; a key in `$ASTRONOUS_HOME/config/loop_guard.yaml` (or `--config`) replaces it.

```yaml
repeat_limit: 4
notes_files: [PROGRESS.md]
read_tools: [read, grep, cat_file]
guidance:
  halt: Write BLOCKED.md with the cause, then stop.
```

## Use

```sh
G="python3 -m astronous.safety.loop_guard"
$G record   --event step.json                      # after a tool call; `-` reads stdin
$G precheck --event next.json --worktree ./work    # before a call: a pointless repeat is blocked
$G check    --event who.json  --worktree ./work    # periodic, from a supervisor
$G finish --task web-shop; $G clean [--apply]      # forget resumptions; list or remove idle state
```

An event is JSON: `task`, `session`, `agent`, `tool`, `arguments`, `work_dir`, `result`, `error`, `exit_code`, `diff_signature`,
`writes`, `read_only`, `waiting`, `at`. In code: `LoopGuard(StateStore(dir, clock), load_config()).precheck(event, worktree)`
returns a `Verdict` (`action`, `kind`, `reason`, `guidance`, `changed`, `diagnostic`). State: `$ASTRONOUS_HOME/loop_guard`.
`ASTRONOUS_LOOP_GUARD=off` disables it. It fails open: unreadable state or git gives `follow` and says why in `diagnostic`.

## Limits
The state of one agent is locked from its load to its save, so calls that end together are all counted. Resumption counts past their
validity are dropped when a new one is added. `finish` exits 1 when the counts cannot be read.
It reads events, not agent logs: an adapter turns a log into events. Without a git worktree or `diff_signature` the no-change rule is silent.
