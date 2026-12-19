# output_digest

Package `astronous.observability.output_digest`. Shortens the long output of a build, a test run or any command so an agent
reads what matters, keeps the full text in a file, and never hides an error.

## How it decides

1. Output within `max_bytes` and `max_lines` passes through untouched and writes nothing (unless `--log-file` is given).
2. A longer one is saved whole, atomically, under `<log root>/<scope or general>/<time>-<label>-<pid>.log` (a name that is taken
   gets `-1`, `-2`...). The summary has a header, the first `head_lines`, every error found in the omitted middle, the last
   `tail_lines` and the path of the full output.
3. An error is a line that matches `error_patterns` and not `benign_patterns` ("0 errors"), or a block such as a traceback.
   Progress lines count only when they match `hard_error_patterns`. The list is broad on purpose: a spare line is cheap.
4. Errors are listed with their line number (`L110:`), once each: a repeat that differs only in digits becomes
   `(same also at: L120, L131)`. Past `max_errors` the rest is named by line range.
5. The summary never exceeds `max(max_bytes, min_summary_bytes)`. It gives up first and last lines before errors, and cuts
   on a character boundary. Invalid bytes are replaced in the summary and kept as they are in the full output.
6. The index `index.jsonl` gets one line for each shortened call and each failing call: time, name, task, exit code, bytes in
   and out, error count, error signature, file. If the signature was seen in the last `repeat_window_minutes` (same task when
   known), a `REPEATED` line follows the header, so the agent changes its hypothesis.
7. `ASTRONOUS_OUTPUT_DIGEST=off` (or `0`, `false`, `no`) and `--raw` show everything and write nothing. If the full text cannot
   be saved, it is shown whole with a warning.

## Configuration

Layers, later wins: `defaults.yaml` next to the code, `$ASTRONOUS_HOME/config/output_digest.yaml`, flags. Unknown keys are refused.
A wrong value in the file is an error that names it, also when a flag replaces the value. The [worker](worker.md) reads the file
of its home when it starts, for the output of its command jobs.

```yaml
log_dir: ~/agent-logs          # default: $ASTRONOUS_HOME/logs/output_digest
max_lines: 80
extra_error_patterns: ['\bKERNEL PANIC\b']   # added to error_patterns
blocks:                         # an error spanning lines: start, indented lines, optional closing line
  - {start: '^Traceback \(most recent call last\)', closing_line: true}
```

Command line: `python -m astronous.observability.output_digest [--scope S] [--label L] [--] cmd args...`, or `--stdin --exit-code N`
after a `tee` (the proof file stays whole). `--json-output FILE` writes the result; if that file cannot be written, the output is still shown and the exit code kept, with a warning on stderr. Task id: `ASTRONOUS_TASK`, else `--scope`.

## API

`digest(data, Request(...), settings, runtime) -> Digest` is the whole decision; `run_command(argv)` runs a command in its own
session and forwards SIGTERM and SIGINT to its group (exit 128 plus the signal; 127 not found; 126 not executable or not a program the system can run).
Windows has no signal to forward, so there the group is ended;
`load_settings(environ, overrides)`; `main(argv)` returns the exit code.

## Limits

- The output is held in memory while it is read; for gigabytes, write it to a file and pass the file.
- It does not mask secrets: put a masking filter before it in the pipe.
- It does not delete old full outputs; `log_dir` only grows until a cleanup removes them.
- Error patterns are text rules, not a parser of each tool; add `extra_error_patterns` for tools it does not know.
