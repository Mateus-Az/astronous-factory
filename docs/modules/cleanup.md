# cleanup

Package `astronous.safety.cleanup`. Finds orphan processes, worktrees of finished requests and old captures, proves each is safe to
remove, and removes only those. Listing is the default; nothing changes without `--apply`.

## How it decides

Every candidate is `safe` (every proof held), `protected` (a rule forbids it) or `uncertain` (a fact is missing). Only `safe` goes.
Unreadable facts, an unlistable machine or a Git failure never count as "nothing there".

1. **Process** (remote work, an expired reservation, or a process inside a finished worktree). The pid keeps its start time and
   command, so a reused pid is protected. The launcher must be gone, or past its deadline plus `owner_grace_seconds`; no request or open
   batch in use may name the owner. The group gets SIGTERM, then SIGKILL after `term_wait_seconds`; a group with an agent or a
   connection gets the signal on the pid alone. The registered folder goes with it, if it is deep enough not to be a system directory.
2. **Worktree**. Inside `worktrees.root`, not reserved, request finished, no process inside, no Git operation open, nothing edited or
   untracked, no commit missing on `git.remote`, and `HEAD` in `git.main_refs` (ancestor, or every commit has an equivalent after a squash).
   Removed without `--force`; dangling records are pruned.
3. **Captures**. A folder named after a finished request needs its branch proved in main; a batch folder must be merged and not among
   the newest `keep_merged_batches`. Only `extensions`, older than `retention_days` (or any age while the disk is under
   `free_disk_goal_gb`), never a link, never outside the root, never under a `keep_markers` file or named by a citation file of an
   unfinished request. Heaviest extension first.

`--apply` takes a lock, refuses facts older than `max_age_minutes` (exit 3) or a second run (exit 4), looks at each safe item again
just before acting, and stops at `max_items_per_run` / `max_gb_per_run` unless `--wide`. Every removal is appended to `history.jsonl`.

## Configuration

`$ASTRONOUS_HOME/config/cleanup.yaml` over `defaults.yaml`, section by section; unknown keys are refused. Facts, written by whoever
runs the factory, at `facts.file`: `{"requests": {"web-shop": {"stage": "main"}}, "batches": {"7": {"merged": true, "sequence": 7,
"requests": ["web-shop"]}}}`. Reservations are those of the machine router.

```yaml
facts: {finished_stages: [main, cancelled]}
git: {repository: /srv/web-shop, main_refs: [origin/main], branch_template: "work/{owner}"}
worktrees: {root: /srv/worktrees, protected: ["release-*"], owner_pattern: '^(?P<owner>.+)-\d{4}$'}
captures: {roots: [/srv/captures], retention_days: 2, keep_merged_batches: 3, keep_markers: [verdict.json]}
```

## In the running factory

`rules.cleanup` in `astronous.yaml`, with the same sections, makes the coordinator look by itself, on its own machine. It writes the
facts from its records, so `facts.file` is not used there.

```yaml
rules:
  cleanup:
    schedule: {every_minutes: 60, apply: false}   # the defaults; `apply: true` removes what is proved safe
    captures: {roots: [/srv/captures]}
```

With `apply` off it only lists: read `$ASTRONOUS_HOME/cleanup/audit.json`, or the line in the log, before you turn it on. The settings are
read when the coordinator starts. The copies and folders of jobs need none of this: the worker that made them removes them when their
request is over.

## API

`python -m astronous.safety.cleanup clean [--only processes,worktrees,captures] [--owner ID] [--apply] [--wide]`, `register`
(remote work just started, with both pids), `release`, `space`. In code: `build_context(load_config(home))`, then
`list_candidates(ctx, Scope())` or `clean_up(ctx, Scope(owner=...), wide=False)`; call it when a request finishes to clean at once.
Reports: `audit.json`, `execution.json`, `history.jsonl` in `$ASTRONOUS_HOME/cleanup/`.

## Limits

- Ignored files go with a worktree, as with `git worktree remove`. The processes of other users cannot be seen, so one working in a
  worktree does not protect it.
- A process group is signaled whole only when the process leads it and no member is an agent, a connection or work of a request
  that is not finished. The folder of a process stays while another process works in it.
- Records of worktrees whose folder is gone are pruned only by a run over all worktrees, and only while their root exists.
- On Linux it reads `/proc`, and the probe and signals need `bash`, `kill` and `ps` on each machine. Windows is asked directly, only for
  this machine. There is no process group there: a process is ended alone, and its children appear in the next audit.
- A remote process is found only through the register, a reservation or a worktree path: nothing is matched by name.
- Citations are plain text searches for a path; the audit is read once per run and each item is looked at again before it is removed.
