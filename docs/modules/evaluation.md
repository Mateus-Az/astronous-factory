# evaluation

Answers one question with evidence: did this change of model, prompt, rule or policy make the factory better?
It runs the same cases with the old and the new configuration and says `better`, `worse`, `same` or
`not enough data`, with the number of runs still needed, the cost and the time.

## Five minutes

From a checkout, set `PYTHONPATH=src` first. This costs nothing: the first campaign uses scripted agents.

```sh
python -m astronous.quality.evaluation verify
python -m astronous.quality.evaluation init first
python -m astronous.quality.evaluation run first/campaign.yaml
python -m astronous.quality.evaluation compare first/campaign.yaml
```

`verify` proves that each case accepts good answers and refuses bad ones. `run` does the missing runs and prints the
verdict. Run it again and nothing is repeated. `compare` reads the stored runs only.

Then edit `first/campaign.yaml` to compare two real configurations:

```yaml
name: smaller-model
cases: [built-in, ../our-cases]
repetitions: 8
cost_limit: 20
run_cost_limit: 0.8
baseline: &side
  command: [agent-cli, run, --json, --model, "{model}", --rules, "{folder}/rules.md"]
  settings: {model: model-large}
  version_command: [agent-cli, --version]
  text_field: result
  cost_field: usage.cost
  unavailable_exit: [75]
  timeout: 20m
candidate:
  <<: *side
  settings: {model: model-small}
```

The program starts in a fresh copy of the project, reads the request from standard input, and ends with one JSON object:
`{"decision": "done", "text": "", "parts": []}`. The other decisions are `question`, `already_done` and `split`.
The instructions for this are added to every request (`answer_instructions`).

Exit codes: 0 better or same, 1 worse, 2 bad input or broken program, 3 not enough data, 130 interrupted.

## Write a case

A case is a folder. Only the first file is required.

| Path | Contents |
|---|---|
| `case.yaml` | `summary`, `request`, `checks`; optional `files`, `check_files`, `setup` |
| `project/` | The project the agent starts from; `files` writes small ones inline |
| `checks/` | Files placed in the project root after the agent ends, so it never sees them; or `check_files` |
| `solutions.yaml` | Known `good` and `bad` answers, for `verify` and scripted agents |

A check has a `name` and one of these:

| Key | Passes when |
|---|---|
| `command: [program, argument]` | It exits with 0 within `timeout` (1m). `{python}` is the current interpreter |
| `decision: [done, question]` | The agent decided one of them |
| `changed_within: ["src/**"]` | Nothing else changed; an empty list means nothing at all changed |
| `answer_matches: "expression"` | The text or the parts of the answer match |
| `minimum_parts: 3` | The agent proposed at least so many different parts |
| `judge: "question"` | A model says yes. At least one other check must be decided by code |

`verify FOLDER` reports a good solution that fails, a bad one that passes, and a check that no bad solution fails.

The six built-in cases: `hidden-security-hole`, `ambiguous-request`, `already-built`, `trivial-but-scary`,
`performance-trap` (counts comparisons, not seconds) and `request-too-big`.

## Replay a past request

```
python -m astronous.quality.evaluation record cases/late-fee --repository ../web-shop \
  --start 1a2b3c4 --accepted 5d6e7f8 --request-file request.md \
  --tests "tests/**" --check "python3 -m unittest discover -s tests -t ."
```

The case holds a copy of the project at `--start`. The tests of the accepted work become hidden checks, and the rest of
that work becomes the known good solution. The repository is only read. Review the folder before you share it: it is a
copy of your code.

## How it decides

1. **Pairs.** Both sides run the same case and repetition next to each other and take turns to go first. Only complete
   pairs are compared.
2. **Passed** means that the agent finished and every check passed. A crash or a timeout is a failure. An unavailable
   agent or a silent judge is not counted and is tried again in the next `run`.
3. **Test.** For each case, every way to deal its passes to the two sides is equally likely if the sides are the same. The
   cases add up to one exact probability. At or below the limit, the verdict is `better` or `worse`.
4. **Looks.** Each reading with new data asks for stronger proof (`error_rate / (n * (n + 1))`), because reading, adding
   runs and reading again would find a false difference sooner or later. All looks together stay within `error_rate`.
5. **Same** needs the whole interval within `smallest_difference`. If neither holds, the answer is `not enough data` and
   the runs that show a difference of that size four times in five. The default is 0.2; half of it needs about four
   times the runs. More cases help as much as more repetitions, and say more.
6. **Cost and time** are reported with a 95 percent interval and never change the verdict.

## Cost, results and crashes

- Before a run starts, `run_cost_limit` is reserved. A run starts only if the campaign stays within `cost_limit` with all
  reservations. An agent that reports no cost is charged the full reservation, and so is a run lost in a crash.
- Results are in `$ASTRONOUS_HOME/evaluation/runs/<configuration>/<case>/<repetition>.json`, with the answer and the
  changes. `configurations/` says what each hash covers: command, settings, contents of the files named with `{folder}/`
  or `files`, variables (hashed), time limit, instructions and version. Any change gives another hash and new runs.
- A stop at any point loses only the runs in progress. A second process on the same folder is refused.

## The judge

`judge: {command: [program]}` in the campaign gets `question`, `request`, `answer` and `changes` as JSON and returns
`{"passed": true, "reason": "", "cost": 0.01}`. Its answers are shown but do not count until people labelled enough of the same runs
and agree with it beyond chance (`judge_trust: {labels: 20, kappa: 0.6}`). People write `labels.yaml` next to the campaign:

```yaml
- {run: 0a1b2c3d4e5f6071/clear-text-1122334455667788/0001, check: clear, passed: true}
```

## Settings

Later wins: `defaults.yaml` in the package, `$ASTRONOUS_HOME/config/evaluation.yaml`, the campaign file, the flags
`--repetitions`, `--cost-limit` and `--state-dir`. An unknown key is refused.

## From code

`load_settings(path, overrides)` then `run(settings, report)` or `compare_stored(settings)`. Other agents and judges
implement the protocols `Agent` and `Judge`; `compare(pairs, case_count, rules)` is pure.

## Limits

- The verdict is about the cases given. Cases that do not look like your work prove nothing about it.
- Checks run the code the agent wrote, with your user. Run untrusted agents inside a container or a virtual machine.
- An agent that writes files which Python or a test tool loads on its own could fake a result; look at `changes`.
- A campaign killed with `kill -9` cannot stop its agents; they end at their own limit.
- On Windows Ctrl+C and Ctrl+Break stop a campaign and its agents. They are ended at once, without time to tidy up, and a
  campaign ended from the task manager cannot stop its agents.
- On Windows every command also receives the variables that system needs (`SYSTEMROOT`, `TEMP`, `PATHEXT` and alike), and
  `HOME` in `pass_environment` brings `USERPROFILE`. A backslash in `--check` and `--setup` belongs to a path there.
- The cost limit trusts `run_cost_limit`: an agent that spends more than that in one run can pass it.
- Time is measured while other runs go on. Use `parallel: 1` when time matters.
- Not tested with a real agent: the tests use scripted agents and small programs.
