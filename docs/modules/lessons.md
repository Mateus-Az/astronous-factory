# lessons

Package `astronous.knowledge.lessons`. A past failure becomes a short rule. The next request gets the rules that fit its files,
topics and environment, as a block that fits a size limit.

## How it decides

- **Evidence is required.** A lesson needs a `source_id`, a symptom, a rule of at most 240 characters, a level, and files or topics.
  A refused lesson changes nothing.
- **Levels, strongest first:** `structure`, `check`, `test`, `warning`. A warning is what no script covers.
- **One lesson per cause and project.** The same id, or the same level, scope, project and rule words, updates in place: occurrences and minutes grow.
  The same `source_id` again changes nothing, so a retry never counts twice.
- **Lessons belong to a project.** A lesson records the project it was learned on (`project`). A search for a project returns only
  its lessons, so what was learned on one project never reaches an agent of another. A lesson stored without a project is returned
  only to a project that does not limit its `accounts`; a project that does never receives it. A search with no project (the
  command line) sees every lesson. Old ledgers load as they are: the missing project is empty.
- **Search is a fixed score:** file match 4, environment 3, topic 2, word in the rule or symptom 1 (case and accents ignored). Ties go
  to more occurrences, then newer, then id. Replaced, promoted, archived and ignored lessons score 0.
- **The prompt block** has whole lessons only, at most `limit` of them and `max_chars` characters, and ends with the number cut.
  Text is one line, without control characters, and a proposal is quoted as "text from a log".
- **Audit** reports: `promote` (a warning failed again after it became active), `pending` (repeated warnings not in force),
  `obsolete` (single occurrence past the age limit, or a file that no longer exists), `stalled` (proposals nobody triaged),
  `ineffective` (handed to jobs and the same failure came back), `integrity`, and `triage` when proposals pile up.
- **Extract** turns JSON-lines failure records into proposals grouped by cause. A source that vanished or shrank is an error.
  Lines end at `\n` only, bytes that are not UTF-8 are replaced, and a record with a non-finite number is skipped. A `per_target`
  cause names its lesson after the target; a target in another script, or a long one, gets a digest so two targets never merge.
- **Audit output** is sorted, so the order of the stored lessons never changes the report. `--repo` only counts files inside the
  repository: `..`, an absolute path or a link out of it is a missing file.

## In the running factory

`coordinator/lesson_keeper.py` runs beside the decisions, every 5 seconds, and reads only what ended since the last time.

1. **Proposed.** A red gate, a batch test once its culprit is known, each finding of a review that asks for changes, and the note of a person
   who sends work back become proposals. Their files are those the text names, or those the request changed; without any there is none.
   A failure of a machine, an account or a conflict between requests proposes nothing.
2. **Confirmed by a person.** `astronous lessons list --state proposal` shows them; `astronous lessons mark <id> active` puts one in force.
   Nobody reads a proposal before that. Rewrite a poor one with `replace`.
3. **Handed out.** Each builder of the same project whose areas, named files or changed files match gets the best `search.limit` of them in its
   [context pack](context_pack.md). A lesson with no file reaches it when one of its topics is the profile or the role of the
   job, or one of its environments is the machine the job runs on. A conversation that goes on gets only those it has not seen.
4. **Retired.** Each builder that received lessons is recorded, with how its work ended. `astronous lessons audit` lists as `ineffective` the
   ones after which the same failure came back, with the share of successes of each; `mark <id> archived` retires it.

No step calls a model. `collect: false` stops the proposals; `max_proposals` stops new ones while that many wait for a person.

## Configuration

Defaults are in `defaults.yaml`; `$ASTRONOUS_HOME/config/lessons.yaml` overrides any key. Unknown keys are errors.

```yaml
collect: true
max_proposals: 200
search: {limit: 3, max_chars: 1200}
audit: {stalled_after_days: 7}
causes:
  - {name: disk, pattern: "no space left", rule: "Free disk space and retry before changing code."}
```

A failure record is one JSON line: `{"source_id", "at", "minutes", "text", "target", "cause"}`; only `source_id` and `text` are required.

## API and command line

`service.register`, `replace`, `mark`, `find`, `extract`, `record_outcome`, `audit_store`, over a `Store(directory)`; time is passed in.
`python -m astronous.knowledge.lessons register|replace|search|extract|mark|outcome|audit|list [--store DIR] [--json]`.
`register` and `replace` warn when a lesson has no file and no topic or environment that could name a profile, role or machine,
because no job would receive it. `search --job J` remembers what job J received; `outcome J --failed --repeated ID` says what came back.

## Limits

- In the running factory a failure counts as the same one only with the same first telling line (numbers and folders aside) or the same rule.
  A reviewer who says it in other words does not; the share of successes then tells more than `ineffective`.
- What ended in the last seconds before the coordinator crashed proposes nothing.
- Matching is by words and path prefixes or globs, not meaning; a lesson whose files, topics and environments have nothing in
  common with the job is not found. A topic reaches a job only when it names its profile or role exactly, and an environment only
  when it names its machine exactly. The profile and role are compared with the lesson topics only, never with its rule or symptom
  text, so a lesson that merely mentions the name is not handed out.
- The store is one YAML file read whole (with libyaml when installed): 2,000 lessons with 10,000 occurrences load in about
  0.6 s; keep it to thousands of lessons, not millions.
- Reading your own artifacts into failure records is an adapter outside this module.
- A lesson is never deleted; `archived` and `ignored` hide it.
- A crash between the save of `lessons.yaml` and the append to the journal loses that one journal line; the lesson is kept and a retry
  does not add it again. Writing the journal first would repeat the line instead.
- Lessons stored before projects were recorded have no project. They go only to projects that do not limit `accounts`, so a
  restricted project never receives them and nothing of it flows into them; a person who wants such a lesson in one project
  replaces it with `project` set. The standalone [context pack](context_pack.md) tool reads its own lessons file and does not
  filter by project.
