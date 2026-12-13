# secrets_gate

Finds secrets and personal data in a diff, a branch history, a log or a repository, and says where, never what.

## How it decides

1. A rule is a regular expression with an optional named filter that removes false positives: placeholders
   (`YOUR_KEY`), values read from the environment, reserved or robot e-mail addresses, short or all-digit literals.
   Of two matches on the same characters, the earlier rule wins.
2. A name alone can block (`.env`, `id_rsa`, `*.pem`, backups); `.env.example` passes. Such a file is never read.
3. A diff reads added lines only, with the real line number. A history reads every commit, so a key added and
   later removed is found, with its commit. Logs use a lower length for literals (6, not 16).
4. A finding is `path`, `line`, `rule`, `category`, `fingerprint` (12 hex of the value's SHA-256) and an action.
   The value is in no output. The gate passes when nothing is left after the waivers.
5. A waiver covers one fingerprint in one path glob (one rule, or all), has an owner and a reason, and lasts at
   most 90 days. Expired, it blocks again and the finding says `waiver_expired`. A bare `*` path is refused.

## Configuration

`$ASTRONOUS_HOME/config/secrets_gate.yaml` over `defaults.yaml`: lists replace, `rules` merge by name,
`disabled_rules` removes rules. Waivers: `$ASTRONOUS_HOME/secrets_gate/waivers.yaml`.
```yaml
base_ref: origin/main
disabled_rules: [phone-number]
rules:
  - name: taxpayer-number          # pattern, group of the value, filter, cheap prefilter words
    category: personal_data
    pattern: '(?<![\d.])\d{3}\.\d{3}\.\d{3}-\d{2}(?!\d)'
    check: cpf_checksum
    needs: ['-']
```
Filters: `live_value`, `literal_value`, `url_password`, `email_address`, `cpf_checksum`. `mask_only: true`: mask, never block.
## API

`Gate(settings, waivers, today)`: `check_patch`, `check_history`, `mask_text`, `mask_line`, `scan_name`, all pure.
`runner` does the I/O (`check_diff`, `check_history`, `check_repo`, `check_folder`, `check_log`); `add_waiver` and
`load_waivers` keep the waiver file. The command line prints one JSON report:

```sh
python -m astronous.safety.secrets_gate diff <worktree> [--base REF]   # also history, repo, folder
python -m astronous.safety.secrets_gate log <file|-> --clean-output F  # masked copy, original kept
python -m astronous.safety.secrets_gate mask < in > out                # also: patch, waivers add|list
```
Exit status: 0 clean, 1 blocked, 2 bad usage or configuration. Git runs without external diff or textconv programs.

## Limits

- It matches formats, not entropy: an unusual token needs its own rule or `mask --values-file`.
- The fingerprint of a guessable value (an e-mail address) can be confirmed against a list of guesses.
- Only `git` diffs are read; files over `max_file_mb`, or with a NUL byte near the start, are skipped.
