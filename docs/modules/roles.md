# roles

Package `astronous.quality.roles`. Short texts for the factory's agents and one verdict format that code can check.

## Purpose
Vague or repeated reviews cost whole rounds. The module gives each role a short text, builds the prompt of a round, and
refuses a verdict with no anchor, a contradiction, or an old commit. It never calls a model.

## How it decides
- Default roles: `builder` (the only one that edits), `planner` (cuts a broad request, see [decomposer](decomposer.md)), `code`, `image` (alias `visual`), `network`, `approver`.
- `assemble`: round 1 gets the full text; round 2 or later adds "check only the diff since the reviewed commit" with the
  open and refuted findings; at the round limit it asks the agent to report no convergence.
- `assemble_next` is for a conversation that goes on: context, what else is known and open findings, without the role text, the criteria and the
  answer format, and with the path of the file that repeats them.
- `pack_text` is a block for what else is known about the work. `diff_from` says that the diff starts at an earlier reviewed commit.
- `notes` are what people added after the work was asked. They get a `NOTES` data block, also in the prompt of a later round,
  and one instruction line that says to take them into account like the request.
- Request, delivery, diff and images sit in data blocks whose marker has a new random suffix per prompt, so text that
  copies the marker cannot close its block. Diff files outside `scope_areas` become a warning and a block. A cut
  diff or delivery text says so in a warning. `result_file` sits outside a block, so it may not hold line breaks or backticks.
- Scope checks look up literal paths and directory prefixes by length. Only wildcard patterns need glob matching.
  A trailing slash also matches a literal directory prefix. Warnings keep the order of files in the diff.
- `validate` takes the last JSON object with a `verdict` key and returns every error at once. A finding needs an anchor
  (`reproduction`, `criterion` or `rule`). `CHANGES` needs a `high` finding of reach `default` or `false_delivery`;
  `APPROVE` allows none. A defect already in the base goes in `observations`.
- A `builder` stops only for what is outside its reach: each question of `BLOCKED` carries `blocker`, one of `access`, `license`,
  `spending`, `deletion`, `environment` or `owned_file`. Without it the answer is invalid; anything else it decides and records.
- A `builder` may list `contested` findings, each with its `proof`. The reviewer gets them with the previous round and answers each
  one in `contested_answers` (`number`, `accepted`, `reason`); `APPROVE` with a refused one is invalid, so the builder alone closes none.
- With `tip_sha` the verdict must carry the same `reviewed_sha`. With `required_scenes`, `image` cannot `APPROVE`
  until an image path names each scene.
- `check` fails a role text that is too long, lacks the data notice, cites a marker the assembler does not fill, names
  a verdict of another contract, or tells a read-only role to edit or run.

## Configuration
Defaults are in `roles.yaml` next to the code; `$ASTRONOUS_HOME/config/roles.yaml` is merged over it (roles by name).
Texts come from `--texts-dir`, then `texts_dir`, then the bundled ones. A relative `texts_dir` is read next to the file
that names it. A role name or alias is letters, digits, `_` or `-`, and names exactly one role.

```yaml
limits: {round_limit: 3, max_findings: 6}
texts_dir: ~/.astronous/roles
tools: {read: [view, grep], write: [view, grep, patch, sh]}
result_tool: patch
roles:
  security: {contract: review, access: read, sections: [CONTEXT, CRITERIA, DIFF]}  # needs security.md
```

## API
```python
config = load_config()
texts = load_texts(config.role("code"), config)
assembly = assemble(config, request_from_mapping(data), texts, make_nonce)  # prompt, tools, warnings
result = validate_output(config, "code", raw_output, Expectations(tip_sha=tip))  # valid, errors, exit_code
```

CLI: `python -m astronous.quality.roles {list|check|assemble|validate}`. `validate` exits 0 for `APPROVE`/`READY`,
1 for `CHANGES`/`ESCALATE`/`BLOCKED`, 3 for `DOUBT` or an invalid verdict; 2 is unusable input.

## Limits
- Verdict words, field names and the four contracts (`review`, `builder`, `approver`, `plan`) are fixed; the rest is data.
- Scenes match the image path, not its label. A `line` in a verdict is a plain decimal number of at most 15 digits.
- The static check is an English text heuristic; set `static_check` words for another language.
