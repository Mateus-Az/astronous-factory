# merge_train

Merges delivered branches in tested batches, takes out the one that breaks, and stops at approval.

## How it decides

1. **Batch.** Ready branches, urgent first and then oldest, up to a size. Risky ones, and what depends on them, travel in a
   separate track. A dependency must be in the target, proved by Git, or earlier in the same batch; this is proved again when the
   batch is stacked on another base.
2. **Lanes.** While a batch awaits approval, the next one is stacked on it, one level deep, and tested in another lane.
3. **Stack.** One merge commit per branch, made in the object store. A conflict ejects the branch and its dependents, unless
   both sides only added lines to a file in `union_files`; replacing a blank line is not adding. A name declared twice is
   refused before any build.
4. **Test.** The whole head runs. Failed tests are repeated; one that passes once is `flaky` and blames nobody. Otherwise stack
   positions run in parallel on free lanes until the first failing one is found, base included, and confirmed by one more run.
5. **Eject.** The culprit leaves, the stack below it is kept, the rest is stacked again and the whole head is retested.
6. **Hold.** A broken base (`base_broken`), an unstable result, `max_runs` or a position that does not build while tests are being
   traced (`failed`, with suspects in `unisolated`) blames nobody. The same work is not tried again until the target
   moves or a person runs `resume` or `reject`.
7. **Approve.** Refused when the target moved, the tests are of another commit, or a branch was withdrawn. A branch that contains the
   withdrawn commit leaves too, until it has a new commit or the same one is delivered again. Git, not a flag, says whether the
   batch landed, so a crash after the push is harmless. The push only goes forward, and only from the base that was tested.

A machine failure ejects nobody: the command exits with 2, and running it again resumes.

## Configuration

`$ASTRONOUS_HOME/config/merge_train.yaml` overrides `defaults.yaml`, which explains every option. A relative `candidates_file` or
`worktrees_dir` is a place under the data directory. The variables of a Git hook reach neither Git nor the runner.
```yaml
repository: ~/code/web-shop
runner: [python3, /srv/web-shop/run_batch.py]
union_files: ["*CHANGELOG.md", "*.registry"]
unique_declarations:
  - {files: ["*.registry"], pattern: 'register\([a-z_]+'}
```

The candidates file is a list that the owner of the requests keeps current. A branch stays in it, ready and with the same
commit, until it lands; otherwise approval withdraws it. Only `id` and `commit` (a full hash) are required:
`{id, commit, risk, areas, depends_on, ready_since, ready, urgent}`.

The runner reads one JSON request on stdin, `{batch, lane, worktree, base, commit, scope, tests}`, with scope `full`, `build`
or `tests`. Its last printed line is the answer described in `defaults.yaml`; anything else is a machine failure. With scope
`tests`, a test that does not exist yet at `commit` did not fail: the branch that brings it must be the one found.

## API

`python -m astronous.quality.merge_train plan|assemble|resume|status|approve|reject` prints JSON; `--help` lists the exit codes.
Call `assemble` once per lane. In Python: `MergeTrain(settings, state_dir, candidates, runner, clock)`.

## Limits

- A branch built on work that was never delivered, or that left in another batch, lands that work with it; only commits of
  branches of the same batch are recognized.
- A lane that is a symbolic link is refused. `worktrees_dir` itself may be one.
- Needs Git 2.38 or later, one clone per project, and a worktree per lane that nobody else uses.
- Rejecting or withdrawing a batch invalidates the one stacked on it, which is stacked and tested again.
- Hooks of the clone run only on the push; what a checkout hook prepared belongs in the runner.
- The runner starts in the directory of the caller: give its files by absolute path. If the train itself is killed, a runner it
  started keeps working in the lane; stop it before running `assemble` again.
- On Windows a Git command that hangs is given up only when the process behind `git.exe` ends, because the train leaves Git in
  the terminal of the caller, where it may ask for a password.
- Approval names a batch, not a commit: read `status` right before approving. Run logs stay until you remove them.
