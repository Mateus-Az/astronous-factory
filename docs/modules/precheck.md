# precheck

Static checks that take seconds, run before a build that takes minutes. It reads one git worktree; it never compiles.

## How it decides

Code only. It compares the worktree with a base (`--base`, else the first existing ref in `base_candidates`) and runs each
rule on the added and removed lines. A rule gives `ok`, `warning` or `rejected`; any `rejected` rejects the change.

| Rule | Rejects when |
|---|---|
| `duplicate_declaration`, `reference_mismatch` | A registered name is declared twice across files, or differs from a reference list; on a name the change never touched it is only a warning (`inherited_declaration`) |
| `layout_contract` | A shader reuses a `(set, binding)` under the same `#if`, or a push-constant block passes the limit |
| `mirror_tests` | A changed file obliges a test that `--tests` leaves out; `required_tests` lists them |
| `unknown_test` | A requested test is declared in no test source (`undeclared_test` warns if only mentioned) |
| `license_integrity` | An asset is a link, or has no manifest entry, another checksum or a license not allowed; the change deleted the manifest; a notice names a forbidden license |
| `conflict_marker` | An added line starts with `<<<<<<<`, `>>>>>>>` or `|||||||` |
| `outside_areas` | With `areas.enforced`, a file outside the areas that the request declared; without it, only a warning |
| `protected_file`, `focused_test`, `disabled_test` | A protected file changed; a test was focused or switched off without `reason:` (`test_integrity` warns when a test file loses assertions) |

After checking declarations, selection scans the sources once for all remaining names made of word characters
and hyphens. Names containing other punctuation get individual boundary checks so overlapping names still count.

The verdict carries a `stamp`: a hash of the commit, merge base and changed files, taken before any content is read. `--verify`
exits 3 when the tree no longer matches, so a verdict is never trusted after another branch landed or a file was edited meanwhile.
The user's Git settings and the variables of a Git hook do not change the result.

## Configuration

Defaults ship in `defaults.yaml`. Your file (`$ASTRONOUS_HOME/config/precheck.yaml`, or `--config`) replaces keys inside
a section and lists whole; unknown keys and values of the wrong type are refused.

```yaml
registries:
  - name: settings
    files: ["config/*_catalog_*.inc"]
    declaration: '^SETTING\w*\(\s*(\w+)\s*,'   # group 1 is the name
    reference: config/reference.txt   # optional reference_name: regex, group 1 is the name
mirrors:
  - {when: ["shaders/**", "src/*layout*.hpp"], require: [shader-contracts]}
licenses: {manifest: assets.yaml}   # allowed_licenses, forbidden_hashes, files: {path: {sha256, license}}
tests: {sources: ["CMakeLists.txt"]}   # where tests are declared
areas: {enforced: true, also: ["tests/**", CHANGELOG.md]}   # `also`: files that any request may change
```

## In the running factory

`rules: {precheck: {}}` in `astronous.yaml` turns it on, with the same keys; the file above is for the command only. The worker then checks the change of a request right after its
checkout and before the first step of its `gate`. A refusal is a failed gate: the request goes back to its builder with
`src/cart.py:41 merge-conflict marker left in the file` as the reason, and no step runs. An approved change keeps its warnings in the
output of the gate. Secrets are looked for earlier, in every commit, before a builder's work leaves its machine.

The factory does not know which tests a gate runs, so there `mirrors` reject nothing by themselves:

- Every step of the `gate` gets the required names in `ASTRONOUS_REQUIRED_TESTS`, one per line; the variable is absent when
  the change requires none. The project's script adds them to its run. Without `ran`, this only informs.
- A gate may declare `ran: reports/tests-ran.txt`, a file inside the project where its steps write the tests they ran, one
  per line (with `variants`, append). Steps that pass fail then, naming each required test that is not in it. A file that
  came with the commit does not count. The factory trusts what the script writes; it cannot see the tests run.
- Only the job `gate` runs the precheck, so `ran` does nothing on the gates of `tests` or `evidence`.

## Use
`python -m astronous.quality.precheck ../web-shop --tests unit,shader-contracts --format lines`, later
`... --verify ~/.astronous/precheck/web-shop.json`. Python: `run(Request(worktree, base, tests, full), load_config(),
clock)` and `is_current(stored, worktree, config)`. Exit codes: 0 approved, 1 rejected, 2 the tool could not run, 3 stale.
The verdict is also stored as JSON in `$ASTRONOUS_HOME/precheck/<worktree>.json` (or `--output`).

## Limits
- In the factory the settings are the same for all projects, and the check takes the place that its gate reserved.
- Comments are C-style only; a file over `limits.max_file_bytes`, with a binary suffix or behind a symbolic link is not read.
- Each Git command may take `limits.git_timeout_s`; after that the verdict is `error`.
- Layout sizes cover basic GLSL types in std430; a block with a struct member is not measured.
- `--full` reads one file at a time but lists every path; it checks that a mirrored test is selected, not that two layouts agree.
