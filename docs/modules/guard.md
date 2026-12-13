# guard

Package `astronous.safety.guard`. Blocks a forbidden command, write or read **before it runs**, with the reason and a safe
alternative. Rules are data in a policy file; the verdict is code. The text is judged statically: nothing runs, no network, no model.

## How it decides
An event has an `action` (`command`, `read`, `write`, `search`), the text or path, working directory, role, branch and a scope
(worktree, delivery, temporary folders, allowed branch). A command line is split into simple commands, following quotes,
separators, redirects, `cd`, `sh -c`, `eval`, `ssh host cmd` and wrappers such as `sudo` or `timeout`, three levels deep.
Variables expand only from the event's environment; what the shell would compute (`$(...)`, unset variables) is never guessed.

Seven rules, in this order; the first violation wins:

| Rule | Denies |
|---|---|
| `role` | `command` or `write` by a read-only role |
| `credential` | naming a credential file (templates and searches for the word are fine) |
| `process` | `pkill`/`pgrep -f`, `killall`, `kill` of a group, plus `blocked_commands` of rule `process` |
| `resource` | `flock` or redirects on forbidden locks, plus `blocked_commands` of rule `resource` (local only) |
| `git` | push to a protected branch, force push outside the allowed branch, `stash`, changes in a protected worktree |
| `removal` | deleting `/`, a home, a scope root, or anything outside the scope (real path checked, links followed) |
| `write` | writing a protected file, or any file outside the scope |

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
- Only the text of a command is seen: `python -c`, scripts and `$(...)` results are not judged.
- Nesting past three levels, functions, aliases and loops are not followed; a `cd` in a subshell is taken to apply afterwards.
- The insistence check reads the last 256 KB of the denial log; the log is not rotated.
