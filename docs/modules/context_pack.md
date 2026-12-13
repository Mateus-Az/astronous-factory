# context_pack

Builds the context an agent receives for one task, within a hard size limit. It reads files and git, never calls a model, and writes only `<output_dir>/<id>.md` (the pack) and `<id>.json` (the manifest), atomically,
under a lock at `<output_dir>.locks/<id>.lock` so a build and a delta never overwrite each other. Package: `astronous.planning.context_pack`.

## How it decides
Sections fill strictly in this order until the budget ends; 12.5% of it is kept for the index of what was left out.
1. **Goal**: id, mode, base commit, risk, areas, text, criteria, shared rule files (path, digest, date; never their text).
2. **Active messages**: what `messaging` keeps for the task or `all`, not cancelled, not confirmed, not expired, already due; urgent first.
3. **Neighbors**: running tasks whose areas overlap or that changed a file this task changed or owns; the task's own requests and
   contract; an excerpt of each predecessor's delivery (`delivery_sections`, `delivery_excerpt_bytes` each).
4. **Lessons**: active lessons of the `lessons` store that match the task's files, topics and environment. The ones that enter the
   pack are recorded there as handed out, which its audit needs.
5. **State**: last commit, changed files, logs, notes, target files. `review` and `resume` add earlier findings and the last gate
   report; `resume` adds one line per earlier attempt.

A state without changed files is left out. `build` lists the tracked files behind areas that are folders or patterns, when there are at
most 40 of them: a longer list costs more than the search it saves.

An item that does not fit is cut (logs, notes and reports keep their end, other text its start) or listed under "Omitted items" with
size, lines and reason: `budget`, `truncated`, `denied_path`, `missing`. The pack never exceeds the budget in UTF-8 bytes. Text from
other tasks, logs and reports is quoted and marked as data. Secrets, private keys, long base64 blocks and denied paths (`.env*`,
`*.pem`, `*.key`, `..`, outside the workspace, plus `denied_paths`) never enter; a target is judged by the name given and by the
file a link really points to, and a notes file or report that links outside its notes directory is not read. Git runs with
`core.fsmonitor`, `log.showSignature` and path quoting set off, so a workspace's own configuration cannot start a program. `status` compares the manifest with the facts of now
(base commit, messages, lessons, neighbor files, rule digests); `delta` prints only what is new and marks it seen.

## In the running factory

Every agent prompt carries the pack of its task, in a block of its own after the criteria; `worker/pack.py` builds it in the folder of the
job. The prompt already states the task and marks data, so the pack is built with `embedded` and repeats neither. When nothing is known
beside the task there is no block. The coordinator sends what only it knows (`coordinator/briefing.py`): confirmed lessons, how the last
tries ended, what the builder claims, and what the same reviewer said before. The worker adds the state of its own tree.

A retry reads only what changed:

| Retry | What the agent reads |
|---|---|
| A builder whose conversation goes on | Findings, failed tries, new lessons and the new places of its answer and messages. The whole text is in a file it may open |
| A builder in a new conversation | Everything, plus the files already changed |
| A reviewer that judged an earlier commit | The diff since that commit and its own open findings; the whole diff is in a file. The whole diff again when the new commit was not built on the old one, or when that text is shorter |

Settings: the keys below under `rules.context_pack`, or in the file on each machine. `budget_bytes` limits the pack, not the task text or the
diff. `rules_files` is part of the goal, so it has no effect in an embedded pack; use the [rulebook](rulebook.md).

## Configuration
Defaults are in `defaults.yaml`; override keys in `$ASTRONOUS_HOME/config/context_pack.yaml`. Path templates take `{home}` and `{id}`.
A task is a mapping in `tasks_file` (`id`, `title`, `text`, `areas`, `criteria`, `risk`, `surfaces`, `stage`, `after`,
`attempts`) or sits under the `task:` key of `--input FILE`, which may also hold `workspace`, `base_sha`, `target_files`, `neighbors`, `lessons`,
`messages`, `logs`. The path of `--input` is stored absolute, and a missing or non-mapping file is a configuration error.

```yaml
budget_bytes: 24000
budget_tokens: 4000              # the smaller of the two wins
tasks_file: "{home}/queue/tasks.yaml"
workspace: "/work/checkouts/{id}"
rules_files: ["/work/rules/COMMON.md"]
trusted_senders: [coordinator]   # their messages are not quoted as data
denied_paths: ["private/*"]
neutralize_slash: true           # a lone /word gets an invisible joiner, so a client does not run it
```

## API and command line
```python
manifest = build_pack(PackRequest("task-a", mode="resume"), settings, Runtime(home, user_home, now, run_git))
pack_status("task-a", settings, runtime)   # {"id", "fresh", "reasons"}; pack_delta(...) lists only what is new
```

`main(argv)`: `build <id> [--mode build|review|resume] [--budget-bytes N] [--budget-tokens N] [--environment E] [--neutralize-slash]
[--mask-paths] [--input FILE] [--json]`, `status <id> [--json]`, `delta <id>`. Exit codes: 0 ok, 1 usage or configuration, 2 disk.

## Recovery

`status` and `delta` check the markdown against the fingerprint of the manifest. After an interrupted build the two files may not
match; both commands then refuse and say to run `build` again.

## Limits
- Two git calls per running neighbor on each build; lift with a shared index of changed files once neighbors number in the hundreds.
- The tasks file is parsed whole on each call; lift with a queue index at tens of thousands of tasks.
- A second reviewer that reads only the new part relies on the first review for the rest.
- Secret masking is pattern based, so it cannot catch every possible secret.
