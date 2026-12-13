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
| `license_integrity` | An asset has no manifest entry, another checksum or a license not allowed; a notice names a forbidden license |
| `conflict_marker` | An added line starts with `<<<<<<<`, `>>>>>>>` or `|||||||` |
| `protected_file`, `focused_test`, `disabled_test` | A protected file changed; a test was focused or switched off without `reason:` (`test_integrity` warns when a test file loses assertions) |

The verdict carries a `stamp`: a hash of the commit, merge base and changed files. `--verify` exits 3 when the tree
no longer matches, so a verdict is never trusted after another branch landed.

## Configuration

Defaults ship in `defaults.yaml`. Your file (`$ASTRONOUS_HOME/config/precheck.yaml`, or `--config`) replaces keys inside
a section and lists whole; unknown keys are refused.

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
```

## Use
`python -m astronous.quality.precheck ../web-shop --tests unit,shader-contracts --format lines`, later
`... --verify ~/.astronous/precheck/web-shop.json`. Python: `run(Request(worktree, base, tests, full), load_config(),
clock)` and `is_current(stored, worktree, config)`. Exit codes: 0 approved, 1 rejected, 2 the tool could not run, 3 stale.
The verdict is also stored as JSON in `$ASTRONOUS_HOME/precheck/<worktree>.json` (or `--output`).

## Limits
- Comments are C-style only; a file over `limits.max_file_bytes` or with a binary suffix is not read.
- Layout sizes cover basic GLSL types in std430; a block with a struct member is not measured.
- `--full` reads one file at a time but lists every path; it checks that a mirrored test is selected, not that two layouts agree.
