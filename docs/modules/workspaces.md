# workspaces

Package `astronous.execution.workspaces`. An agent starts in seconds because its copy of the project, with dependencies installed, was
made before it asked. Each copy serves one agent and is then deleted.

## Use it in five minutes

1. Say where the project is, how to install it, and which files decide the result. Put this in
   `$ASTRONOUS_HOME/config/workspaces.yaml`:

```yaml
limits: {keep_free: 1GB}
projects:
  web-shop:
    repository: /srv/web-shop        # a local Git repository
    base: main                       # what new requests start from; default origin/main
    prepare:                         # argument lists, run in order; no shell unless you name one
      - [sh, -c, "mkdir -p installed && cp deps.lock installed/"]
    key_files: [deps.lock]           # when one changes, everything is prepared again
    ready: 2                         # copies waiting for an agent
```

   A real project would have `prepare: [[npm, ci]]` with `key_files: [package-lock.json]`, or
   `prepare: [[python3, -m, venv, .venv], [.venv/bin/pip, install, -r, requirements.txt]]` with `key_files: [requirements.txt]`.

2. Prepare, take a copy, return it:

```console
$ python -m astronous.execution.workspaces warm
web-shop: template built, 2 ready
$ python -m astronous.execution.workspaces lease web-shop --holder request-1
/srv/factory/workspaces/copies/5f0c7be2a91d4c33/web-shop-5f0c7be2
$ python -m astronous.execution.workspaces renew request-1
renewed
$ python -m astronous.execution.workspaces release request-1
returned
$ python -m astronous.execution.workspaces warm web-shop
web-shop: template is current, 2 ready
$ python -m astronous.execution.workspaces recover
removed 0, kept 0 with unpublished work
$ python -m astronous.execution.workspaces status
web-shop: 2 ready
  template 1b5c0d6f8e21: prepared in 0.1 s, 88.0 KB, copies share it
  started ready 1 times: 0.02 s on average, 0.09 s without the pool
  saved 0.1 s of waiting
```

3. Run `warm` whenever the base moves and after leases; run `recover` when the machine starts and every few minutes.

`release` exits with 3 and keeps the copy when it has work that is not in the repository: edited or new files, commits on any branch,
a stash. `status` lists kept copies; `discard ID` deletes one after you looked. Other exit codes: 1 the pool could not do it, 2 bad
input or configuration.

## In the running factory

```yaml
projects:
  web-shop:
    workspace: {prepare: [[npm, ci]], key_files: [package-lock.json], ready: 2}   # `{}` is enough without dependencies
machines:
  machine-a:
    workspaces: {limits: {disk: 40GB, keep_free: 5GB}}                            # optional
```

With this in `astronous.yaml` the worker takes every copy of the project from the pool in `$ASTRONOUS_HOME/workspaces`: for the builder,
the gate, the reviewers, the batch, its tests and evidence, the search for a culprit, and the proof of a finding. A merge needs no copy.
`repository` and `base` are those of the project. Without `workspace` nothing changes: each job makes a plain checkout.

- **The template is made first.** Jobs that start together wait for it, so a large project is written to the disk once. Every minute the
  worker moves the waiting copies to the base of now and prepares the missing ones.
- **A job gives its copy back when it ends.** A builder's copy stays while its session may go on, until the request is over. What a check
  leaves behind is deleted. A builder's copy with work that is not in the repository is kept, and `astronous workspaces status` shows it.
- **A repository on the same disk is not stored twice**: the worker links its objects. Put `$ASTRONOUS_HOME` on the disk of the project, on
  a file system that shares content, such as Btrfs or XFS. On others a copy is a real one.

## How it works

1. **Template.** `warm` checks out the base in a new folder, runs `prepare`, and stores the result under a key: a hash of the
   repository, the commands, `environment`, the output of `versions`, and the content of `key_files`. A template never changes and no
   agent receives it. Failed commands wait `retry_after` before they run again on the same files.
2. **Ready copies.** Made from the template, sharing content on disk where the file system can (tested with one file, not guessed from
   its name), really copied where it cannot. Hard links are never used: a write through one would change every copy. Scripts, settings
   and links in which an installer wrote the absolute path of the template are corrected to name the copy.
3. **Lease.** `ready`: a waiting copy moves to the commit asked for. `copied`: none was waiting, so the template is copied. `alone`:
   the commit has other key files, so the commands run inside its own copy. If they fail the agent still gets a clean checkout and the
   reason in `problem`, because it may be the one to fix it.
4. **Return.** The copy is checked for unpublished work and deleted. It is never cleaned for the next agent: what was left behind
   cannot be listed, so it cannot be proved gone.

Each copy is a Git repository of its own that borrows the objects of the project's. A linked worktree would share configuration, hooks
and branches, and what one agent wrote there would run for the next.

**Names.** The working folder is `copies/<id>/<project>-<first 8 of the id>` and keeps that name while the copy lives. Many tools take the name
of the current folder as their identity, such as compose projects and the caches of remote builds, so two copies in use never share one.
The worker does the same for a plain checkout. A copy made under the old name `tree` stays with its holder until it goes; one that was
only waiting is made again. The prepare commands of the base still run in a folder called `tree`.

**Caches.** `caches` maps the variable a tool reads to what agents get. `private`: an empty folder that goes with the copy.
`read_only`: the shared one. Only the prepare commands of the base write to the shared cache; a request's commit never does. Temporary
files (`TMPDIR`, on Windows also `TEMP` and `TMP`) are always private.

**Limits.** `copies`, `disk` and `keep_free` hold for the machine. The oldest unused copy or template goes first. Copies in use or
with unpublished work never go; when only those are left, the request is refused with the numbers. `warm` never takes ready copies of
the current template of another project.

**Crash.** The disk is the only memory. A folder being filled holds a kernel lock; without its process it is a leftover that no agent
has seen. An interrupted return is checked again. A copy with a damaged record is kept and shown, never deleted.

**Windows.** The same pool, with these differences, all in `astronous.execution.system`:

- A copy is a real one, and sizes are those of the files: there is no request to share content and no count of blocks.
- Every copy has `core.longpaths`, and the pool itself copies, measures and removes paths longer than 260 characters.
- Every copy and clone has `core.autocrlf=false`, so its files are the bytes of the commit.
- The old place is corrected in a copy in the three ways programs write it: `C:\place`, `C:/place` and the `C:\\place` of JSON.
- A closed shared cache refuses new files through its access list, because the write permission of a folder stops nothing there.
- A link to a folder is a junction, which needs no special right. Junctions inside a template stay junctions and lead into the copy.
- Read-only files, such as the objects of Git, are removed. A file or folder that a program still holds is tried again for about 4 s.
  After that `release` fails and says so, the copy stays `returning`, and every `recover` tries again.

## Configuration

Only `repository` is required. `defaults` takes every project key except `repository`. Unknown keys are refused.

| Key | Default | Meaning |
|---|---|---|
| `limits.copies`, `limits.disk`, `limits.keep_free` | `200`, `100GB`, `10GB` | Every copy, what templates and copies wrote, and free disk to leave |
| `limits.cache` | `10GB` | Per project; a shared cache above it is emptied |
| `lease` | `1d` | Without `renew` for this long, `recover` takes the copy back |
| `retry_after` | `15m` | Pause after failed prepare commands |
| `projects.*.key_files` | none | A name fits in any folder; with a `/` it fits the whole path; `*` is allowed. Required with `prepare` |
| `projects.*.versions` | none | Commands such as `[node, --version]` whose output is part of the key |
| `projects.*.ready`, `timeout` | `2`, `20m` | Copies waiting; limit of each prepare command |
| `projects.*.environment`, `inherit` | none | Variables to set, and names to pass on. Nothing else of the factory's environment is passed |
| `projects.*.caches` | `XDG_CACHE_HOME: private` | Variable to `private` or `read_only`, such as `npm_config_cache: read_only` |

## API

`Pool(root, settings, Ports(run_command))`, then `warm(project, base_commit)`, `lease(Request(project, commit, holder))`,
`find(holder)`, `renew(holders)`, `release(holder)`, `discard(holder)`, `recover()`. All are safe from several threads and processes.
`Ports.run` is where a sandbox goes: `Command.trusted` is false when the commit may come from an agent.

## Measured

One laptop, a generated project of 2,000 tracked files whose prepare command writes 20,000 files of 4 KB and then sleeps 10 s to stand
for downloads; no agent ran.

| | Btrfs, content shared | tmpfs, real copies |
|---|---|---|
| Without the pool: checkout and prepare | 12.2 s | 10.6 s |
| `ready` | 0.02 s | 0.01 s |
| `copied` | 1.1 s | 2.2 s |
| Disk written per copy | 0 MB of content | 79 MB |

A generated project of 2 GB in 500 files that do not compress, plus 4,000 small ones, on Btrfs, taken through the worker with no
`prepare`; no agent ran and the laptop was in use:

| | Time | Disk taken |
|---|---|---|
| First copy, with the template | 23 s | 2,000 MB |
| Copies 2 to 10, each | 0.2 to 2.4 s | 0.1 MB of free space; 3.5 MB exclusive to all ten, as Btrfs counts |
| Giving one back | 0.1 s | |
| A plain checkout, for comparison | 18 s | 2,000 MB |

A test leases 24 copies from 8 threads while 1,000 others are in use. `status` shows the same comparison for your own projects.

## Limits

- Agents run as the same user unless a sandbox holds them, so a hostile one can still reach another copy by its path, or give itself
  write permission in a shared cache. Mount `Workspace.read_only` without write access and only `Workspace.path` with it.
- Files that a tool compiled with an absolute path inside cannot be corrected; `template.json` counts them in `fixed_paths`. They fail
  loudly, because the path no longer exists.
- Disk use counts what the pool wrote, not what agents add later; `keep_free` covers that.
- A commit that changes a key file finds no template, so its copy is a whole one, prepared alone.
- Ignored files are not work: what an agent leaves only there is deleted with the copy.
- Sharing content on disk uses a Linux request; other systems make real copies, also ReFS on Windows.
- The repository must keep its objects while copies exist: no shallow clones, and no pruning of commits in use.
- Shared caches have no write permission between uses, so `rm -rf` on the pool's root needs `chmod -R u+w` first.
