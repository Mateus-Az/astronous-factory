# lessons

Package `astronous.knowledge.lessons`. A past failure becomes a short rule. The next request gets the rules that fit its files,
topics and environment, as a block that fits a size limit.

## How it decides

- **Evidence is required.** A lesson needs a `source_id`, a symptom, a rule of at most 240 characters, a level, and files or topics.
  A refused lesson changes nothing.
- **Levels, strongest first:** `structure`, `check`, `test`, `warning`. A warning is what no script covers.
- **One lesson per cause.** The same id, or the same level, scope and rule words, updates in place: occurrences and minutes grow.
  The same `source_id` again changes nothing, so a retry never counts twice.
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

## Configuration

Defaults are in `defaults.yaml`; `$ASTRONOUS_HOME/config/lessons.yaml` overrides any key. Unknown keys are errors.

```yaml
search: {limit: 3, max_chars: 1200}
audit: {stalled_after_days: 7}
causes:
  - {name: disk, pattern: "no space left", rule: "Free disk space and retry before changing code."}
```

A failure record is one JSON line: `{"source_id", "at", "minutes", "text", "target", "cause"}`; only `source_id` and `text` are required.

## API and command line

`service.register`, `replace`, `mark`, `find`, `extract`, `record_outcome`, `audit_store`, over a `Store(directory)`; time is passed in.
`python -m astronous.knowledge.lessons register|replace|search|extract|mark|outcome|audit|list [--store DIR] [--json]`.
`search --job J` remembers what job J received; `outcome J --failed --repeated ID` says what came back.

## Limits

- Matching is by words and path prefixes or globs, not meaning; a lesson with no topics or files in common is not found.
- The store is one YAML file read whole (with libyaml when installed): 2,000 lessons with 10,000 occurrences load in about
  0.6 s; keep it to thousands of lessons, not millions.
- Reading your own artifacts into failure records is an adapter outside this module.
- A lesson is never deleted; `archived` and `ignored` hide it.
- A crash between the save of `lessons.yaml` and the append to the journal loses that one journal line; the lesson is kept and a retry
  does not add it again. Writing the journal first would repeat the line instead.
