# mutation

Breaks, on purpose, the lines a change added and requires the tests to notice. A new test that stays green
when the line it protects is wrong does not protect anything.

## How it decides

1. `git diff -U0 <base_ref>...HEAD` gives the added lines of production files, whatever the user's Git diff
   settings. Tests, docs, fixtures, vendored code, symbolic links, comments, imports, blank lines, logging calls,
   docstrings and multi-line f-strings are left out. `base_ref` cannot start with `-`.
2. Each line gets up to one change per rule, in file and line order, until `max_mutations`: `loop_jump`
   (`break` and `continue`), `comparison`, `logic`, `invert_condition`, `drop_return` (Python), `boolean`.
   Strings and trailing comments are never touched; a Python change that no longer compiles is dropped.
3. The command runs once with nothing broken. If it fails, the result is `skipped: baseline_failed`.
4. For each mutation the line is replaced, the command runs in its own process group, and the original bytes
   come back (`finally`, SIGTERM or Ctrl+Break on Windows, and a restore journal for `kill -9`; the next run reads it first).
5. Exit status of the command: 0 is `survived`; a timeout is `timed_out` (counted as noticed); a build error
   matching the language's `compile_error_pattern` is `compile_error` (left out of the rate); else `killed`.
6. A target that is heavy (name matches `heavy_target_pattern`, or more than `max_target_sources` sources)
   removes the compiled-language mutations; interpreted ones still run.

Verdict: `passed`, `warning` (something survived), `skipped` (with a reason) or `error`. `mode: report` always
exits 0; `mode: require` exits 1 on a survivor; bad input exits 2. Without `command`, or with `list_only`, it
lists mutations and writes nothing in the worktree.

## Configuration

Layers, later wins: `defaults.yaml` next to the code, `$ASTRONOUS_HOME/config/mutation.yaml`, `--input <file>`,
flags. Every key of `defaults.yaml` can be overridden, including `languages`, merged by name.

```yaml
command: python3 -m unittest discover -s tests   # `{file}` stands for the mutated file; a list works too
base_ref: origin/main
mode: require
targets: [web-shop-tests, {name: render-gpu, sources: 40}]
languages:
  go: {syntax: c_like, extensions: [.go], compiled: true, compile_error_pattern: '\.go:\d+:\d+: '}
```

## API

`mutation.main(argv, environ)` returns the exit status. `mutation.build_config(settings, environ)`,
`mutation.discover(config)` (list, no side effects) and `mutation.run(config, environ, clock)` return a `Report`
(`to_dict()`, `to_markdown()`). The report goes to `output_json` or `<state_dir>/<commit digest>.json`.
Run it as `python -m astronous.quality.mutation --worktree <path>`.

## Recovery

The original bytes are written to the journal before the source is touched, so a failed journal leaves the source as it was.
A run that died takes the journal back: a source that went missing is written again from it, with default permissions.
A path that is no longer a regular file stops the recovery and leaves the journal in place.

## Limits

- Textual rules, not a parser: a rare change compiles and means nothing. Each rule changes only its first match.
- Compiled languages: one build per mutation, so keep targets small; the check never builds for you.
- On Windows a backslash in `command` belongs to a path: `"C:\tools\python.exe" -m unittest`. Use quotes around a space.
- It writes into the worktree while it runs. Use a worktree nobody else is reading. Two runs on the same
  worktree take turns (a lock in `state_dir`), so the second waits for the first.
