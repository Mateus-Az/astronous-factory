# guard

Package `astronous.safety.guard`. Blocks a forbidden command, write or read **before it runs**, with the reason and a safe
alternative. Rules are data in a policy file; the verdict is code. The text is judged statically: nothing runs, no network,
no model.

## How it decides
An event has an `action` (`command`, `read`, `write`, `search`), the text or path, working directory, role, branch and a scope
(worktree, delivery, temporary folders, allowed branch). A command line is split into simple commands, following quotes,
separators, redirects, braces, groups, `cd`, `sh -c`, `eval`, `trap`, here-documents given to a shell, `ssh host cmd`,
`find -exec` and wrappers such as `sudo` or `timeout`, ten levels deep. Every wrapper is judged as well as what it runs.
Variables expand from the event's environment and from assignments on the line; what the shell would compute (`$(...)`, unset
variables) is never guessed. A path with an unknown part is denied only when its known folder cannot hold the scope.

Seven rules, in this order; the first violation wins:

| Rule | Denies |
|---|---|
| `role` | `command` or `write` by a read-only role |
| `credential` | naming a credential file, also inside a word (`host:.env`, `f=@.env`); templates and searches are fine |
| `process` | `pkill`/`pgrep -f`, `killall`, `kill` of a group or of everything, plus `blocked_commands` of rule `process` |
| `resource` | `flock` or redirects on forbidden locks, plus `blocked_commands` of rule `resource` (local only) |
| `git` | push to a protected branch, force push or branch deletion outside the allowed branch, `stash`, changes in a protected worktree |
| `removal` | deleting or moving away `/`, a home, a scope root, or anything outside the scope (real path checked, links followed) |
| `write` | writing or removing a protected file, or writing any file outside the scope (redirects, `tee`, `cp`, `mv`, `ln`, `install`, `dd`, `touch`, `truncate`, `sed -i`, `perl -i`, `curl -o`, `wget -O`) |

A rule in `observe_rules` only warns and logs a simulated line. Scope and role in `$ASTRONOUS_HOME/guard/scopes/<task>.json`
replace those in the event: text sent by an agent is data, not authority.

## Configuration
Shipped defaults: `defaults.yaml` next to the code. Override in `$ASTRONOUS_HOME/config/guard.yaml`; unknown keys are refused.
```yaml
protected_branches: [main, release]
protected_worktrees: ["reference-*"]
forbidden_locks: ["/tmp/shared-gpu-*"]
observe_rules: [removal]
blocked_commands:
  - {command: cmake, arguments: [--build], rule: resource, reason: "heavy build; use the build helper"}
  - {command: session, arguments: [stop, delete], rule: process}
```

## API
- `Guard(environ, clock, resolve_real, policy).judge(raw)` decides; `.check(raw)` also logs to `guard/denials.jsonl` and sets
  `insistent` on the third denial of one rule for one task in 10 minutes. Both fail open: a bad event or policy allows the
  action and fills `internal_error`.
- `evaluate(event, policy, resolve_real)` is the pure core. `audit_log(lines, guard, base_event)` replays an agent log.
- Command line: `python -m astronous.safety.guard evaluate|audit|hook|insistent`. Exit 0 allowed, 1 denied, 2 bad input; `hook`
  exits 2 to deny. `ASTRONOUS_GUARD=0` or `enabled: false` switches it off.

## Limits
- Only the text of a command is seen: `python -c`, scripts, Git aliases, `$(...)` results and names that reach `xargs` through a
  pipe are not judged. The guard stops mistakes early; it is not a sandbox.
- Nesting past ten levels, more than 300,000 characters of nested text, calls of functions, aliases and loop variables are not
  followed.
- Writes are known only for the commands in the table; `tar`, `rsync`, `patch` and others are not read. On Windows the same holds for the
  commands of PowerShell and `cmd` that write, copy, move, rename or download; .NET calls in a command are not read.
- A copy onto a folder written as a plain name (`cp x/AGENTS.md docs`) is judged as the name, not as the file inside it.
- The insistence check reads the last 256 KB of the denial log; the log is not rotated.
