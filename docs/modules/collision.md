# collision

Warns when two live branches change the same function or pull in opposite directions, while both agents are still working. Git only
tells at merge time, and never when the text merges but the effects cancel out: one branch fills a field, the other clears it.

It only reads: uncommitted edits become a commit in a temporary directory, never in the repository.

## How it decides

| Kind | Severity | When |
|---|---|---|
| `opposite_change` | high | In one function, a side resets, negates or removes a name the other side's new lines use |
| `git_conflict` | high | A merge simulated in memory conflicts there |
| `same_scope` | medium | Both change code in one function, or within `near_lines` where no function is known |
| `duplicate_entry` | medium | Both add the same entry to an append-only file |
| `same_file` | low | Both change distant parts of one file |

Identical changes in one place, work merged from the other branch or from the base, and comments alone raise no warning. Each branch is also compared
with the base. What cannot be read (missing worktree, merge in progress, Git error) is listed in `unchecked`, never counted as clean.

Cost follows what changed: only branches that share a file are compared, and with `changed` and `previous` only the branches that moved,
their neighbors, and those touching files the base changed are read again. Git is asked per branch, and per pair only when edits that
may conflict lie close: branches that only add lines to one append-only file cost no merge.

## Configuration

`$ASTRONOUS_HOME/config/collision.yaml` overrides any key of `defaults.yaml`; a list replaces the default list.

```yaml
base_refs: [origin/develop, develop]
append_only:
  - files: ['routes*.txt']
    entry: '^route\s+(\w+)'     # the group names the entry
```

## In the running factory

`rules: {collision: {}}` in `astronous.yaml` turns it on, with the same keys; the file above is for the command only. The machine that watches a repository compares the last
delivered commit of every open request with the others and with the base, before a batch joins them, and only when one of them moved.
Running agents of both requests get one message that names the other request and the files. `notice_severity` decides what counts:
`high` by default, `low` for any file that both change. The base is the one of the project, so `base_refs` is not used.

Requests that declare a common area never start together, with or without this; the coordinator does that by name alone.

## API

```python
report = scan([Branch("cart", Path("/work/cart")), Branch("login", Path("/work/shop"), ref="login")], load_settings())
report = scan(branches, settings, changed={"cart"}, previous=report)
plan = plan_notices(report, delivered, settings.notice_severity)   # plan.send, plan.close; the caller delivers and stores
```

Command: `python -m astronous.quality.collision scan --branches branches.yaml [--changed cart] [--json]` (`branches.yaml` maps each name to a worktree path or to `{path, ref}`), or `pair PATH_A PATH_B`. `scan` keeps its report in `$ASTRONOUS_HOME/collision/last.json`; scans at the same time wait for each other. Exit code: 1 collision found, 2 something was not checked, 0 clean.

## Limits

- In the factory a collision stops nothing: the batch leaves out what does not merge. Work that nobody delivered yet is not compared.
- Needs Git 2.38 or later. It reads text, not types: no aliases and no effects between functions. An opposite change is a strong hint, not a proof.
- A file over `max_file_bytes`, or with a line over `max_line_length`, is compared by position only.
- The base is the local reference: fetch first. After a settings change, run a full scan.
- Uncommitted deletions and edits reached through a linked directory are not seen: sparse worktrees would look like mass deletions.
- Branches in separate clones are reported as unchecked; fetch them into one repository and list them by `ref`.
