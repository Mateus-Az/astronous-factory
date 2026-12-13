# decomposer

Package `astronous.planning.decomposer`. Takes a request already cut into slices, checks it as a whole, orders it so blockers
come first and saves a plan. It never calls an agent and never edits the queue: code decides, the author of the cut writes.

## How it decides

A request is accepted completely or refused completely. A refusal lists every error and saves nothing.

1. Each slice has a title, a self-contained text (no "same method as the other slice"), a narrow `areas` list, a risk, surfaces and
   at least one criterion. An area is a path prefix below the repository root, spelled one way (`./src`, `src//` and `src/.` are
   `src`); an absolute path, `..` or the root itself is refused, and `broad_areas` is checked on the spelled-one-way form. A vague word ("better", "improve") needs proof in the same sentence: a number, a test, a log or an image.
2. Each slice has an estimate from 1 to `max_minutes` and at most `max_files` expected files.
3. Keys and ids are unique, ids are not in the queue, `after` names a slice or a queued task, and there is no cycle.
4. `expand_contract` needs one `expand` slice, one or more `migrate` slices that depend on it, and one `contract` slice that
   depends on all of them. Validation indexes the contraction's dependencies once and reports missing migrations
   in request order.
5. A `parent` must be queued and not in a locked state. A slice waits for running tasks whose areas overlap its own.

Ready slices keep the order of the request, so the same facts always give the same plan. Each text ends with one
`Acceptance criteria:` section and one `Depends on:` line with the final ids. A line of the text that starts with a
`dependency_line_prefixes` word is replaced only when it has a colon after it or names one of the slice's blockers; "After the
migration, remove the flag." stays. `after` and `items` are lists of words or numbers, read as text.

## Configuration

Defaults are in `defaults.yaml`. Override any key in `$ASTRONOUS_HOME/config/decomposer.yaml` or with `--config`.

```yaml
max_minutes: 30
broad_areas: [src, app]
locked_states: [build, gate, review, main]   # stages of engine.state
vague_terms: ['\bbetter\b', '\bfaster\b']
queue_file: ~/.astronous/queue.yaml   # {tasks: [{id, areas, stage, items, risk, surfaces}]}
```

## Use

```sh
python3 -m astronous.planning.decomposer [--config FILE] evaluate request.yaml   # prints the decision, saves nothing
python3 -m astronous.planning.decomposer [--config FILE] save request.yaml       # also writes <plans_dir>/<id>.yaml
python3 -m astronous.planning.decomposer [--config FILE] continue task-id --report report.md   # draft from "## Remaining"
```

A request file (or `-` for standard input) is a YAML or JSON mapping with `request` (the summary text) and `slices`. A slice has
`key`, `title`, `text`, `areas`, `risk`, `surfaces`, `estimate_minutes`, `expected_files` (an integer) and `criteria`, and may
have `after` and `items`.

Exit codes: 0 accepted or split, 1 refused by a rule, 2 unreadable input or disk error. In code:
`decompose(parse_request(text), queue, load_settings(), now)` returns a `Decision` whose `outcome` is `accepted` (one slice),
`split` or `refused`, and whose `tasks` are ready to queue.

## Limits

- It checks a cut; it does not make one. Vague-word and proof detection is pattern matching, a floor and not a judge.
- Estimates are the author's; nothing here compares them with real durations.
- Saving is two atomic writes (plan, then parent registry), not one transaction; a failure between them says what was saved.
  Saving holds `<plans_dir>.lock`, so two processes cannot both write the same plan id.
  Repeating the identical decision finishes a missing registry entry; the registry must be a file of its own, not the plan or its folder.
- A continuation draft reads `## Remaining` with Unix or Windows line endings; items are `-`, `*`, `1.` or `1)` bullets.
- Two plans with the same first task in the same second collide on purpose; the second save fails.
