# rulebook

Package `astronous.knowledge.rulebook`. Your own rules and skills: write a sentence or drop a file, and every agent that needs it
receives it from its next task on. No code, no restart.

## Five minute guide

Open a terminal in this repository. `astronous rules` and `astronous skills` are the same commands.

**1. Say it once.** Every agent receives this from now on:

```sh
astronous rules add "Explain in the commit why a new dependency is worth it."
```

**2. Say who it is for.** `--project`, `--role`, `--stage`, `--path` and `--provider` narrow a rule; leave out what does not matter:

```sh
astronous rules add "Take colors from the design tokens." --project web-shop --role builder --path "src/ui/**" --name design-tokens
```

A file does the same. The text is enough; the lines between `---` are optional:

```sh
cat > "${ASTRONOUS_HOME:-$HOME/.astronous}/rulebook/rules/test-names.md" <<'END'
---
project: web-shop
path: tests
---
Name a test after the behavior it protects.
END
```

**3. See who receives what, and why.** This prints the exact text an agent would get, with the size of each item:

```sh
astronous rules explain --project web-shop --role builder --path src/ui/form.ts
```

**4. Make a rule block.** Code between backquotes is enough for `--enforce` to find the check. Such a rule starts as a draft, so first
see what it would block today, then turn it on:

```sh
astronous rules add 'Never leave `console.log` in the code.' --name no-console-log --enforce
astronous rules try no-console-log --on docs
astronous rules on no-console-log
```

**5. Change your mind.** Every change is kept with who, when and why:

```sh
astronous rules off design-tokens --why "the tokens are being replaced"
astronous rules undo
astronous rules show design-tokens
astronous rules list
```

**6. Teach a longer job.** A skill is a folder with a `SKILL.md`. Agents see its name and description, and read the rest when they need
it. Its scripts run only after you read them and allow them; an edited script has to be allowed again:

```sh
astronous skills import examples/rulebook
astronous skills show release-notes
astronous skills allow release-notes
```

**7. Ask if all is well.** It names every file with a problem, with its line, and what to do about it:

```sh
astronous rules check
```

It also names each path pattern that matches no file of the projects it is for: the `repository` of each project in
`astronous.yaml` that is a folder on this machine, and `--folder PATH` for a copy you point at. A pattern may be written
before the folder exists, so it is a note, not a problem. `astronous rules edit NAME` opens an item in your editor, or
changes it with the options of `add`; `--home` points at another data folder and `--json` prints any answer for a script.

## How it decides

- **Who receives a rule.** All fields of its scope have to fit: `project`, `role`, `stage`, `path`, `provider`. A field the request leaves
  out does not filter, and the reason says so.
- **Two rules about one subject.** The subject is `topic`, else the pattern or the unit of size of a check, else the text. The rule that
  names more fields wins; between equals, the one with the deeper path. Still equal for the same work is a conflict: the later change is
  refused with both names, never decided in silence. Rules about different subjects add up.
- **What an agent reads.** Checked rules, other rules, then skills; the most specific first. Whole items only, up to `max_bytes`; what did
  not fit is named in the text and in `explain`.
- **What the gate blocks.** `gate` judges the files a worktree changed since it left its base. A pattern is looked for in one line at a
  time.

| In the file | Option | Blocks |
|---|---|---|
| `forbid: 'console\.log'` | `--forbid` | a new line that fits the regular expression |
| `require: 'License'` | `--require` | a changed file where no line fits it |
| `forbid_path: ["db/migrations/**"]` | `--forbid-path` | a change to these files |
| `max_size: 400 lines` | `--max-size` | a changed file over the limit, in `lines`, `KB` or `MB` |
| `command: [npm, run, lint]` | `--command` | the change, when the program ends with another code than 0; `timeout` is in seconds |

- **Three answers.** `passed` (exit 0), `blocked` (1), and `no answer` (2): a pattern that takes too long, a command that does not end or
  that nobody allowed. No answer is never a pass, and never the fault of the work.
- **States.** `draft`, `active`, `off`. A rule without `state` is active, and a rule with a check is a draft.

## Files

| Path in `$ASTRONOUS_HOME` | Contents |
|---|---|
| `rulebook/rules/NAME.md`, `rulebook/skills/NAME/SKILL.md` | Yours. Edit them in any editor; make this folder your own private Git repository if you like |
| `rulebook-state/` | Who changed what and why, every accepted version, and permissions. Not for Git: a copy of it would copy permissions |

A file with a problem is reported as `rules/NAME.md:LINE` and its last good version stays in use. A path pattern is relative to the project:
`*` stays in a folder, `**` crosses folders, and a plain folder covers what is inside. Write it with `/` on every system; on Windows the
paths it is compared with may have `\`.

## What it will not do

- Run something that nobody allowed. A permission belongs to the exact content: of a command with its limit and scope, or of every file
  beside `SKILL.md`. Scripts start with `#!`, run from a checked copy, without a shell, with a time limit and a short environment.
- Loosen `guard` or `secrets_gate`. A rule only adds blocks; a command that `guard` denies and a text with a secret are refused.
- Believe the project. Its `.astronous/rules` and `.astronous/skills` are ignored until you list it in `trusted_projects`; then they hold for
  that project only, never replace yours, and work that edits them is blocked.
- Follow a symbolic link, a Windows junction, or a pattern that leaves the project.
- Obey an agent: the commands that change the rulebook refuse to run inside an agent's environment.

## Configuration

Defaults are in `defaults.yaml`. Override any key in `$ASTRONOUS_HOME/config/rulebook.yaml`, or under `rules.rulebook` in `astronous.yaml`,
not in both. Unknown keys are errors.

```yaml
folder: ~/work/my-factory-rules   # default: $ASTRONOUS_HOME/rulebook
max_bytes: 6000                   # of everything one agent receives from here
command_seconds: 120
pattern_seconds: 2
trusted_projects: [web-shop]
```

## API

```python
owner = OwnerRules(home)  # keep one for the whole process; safe for threads
work = Request(project="web-shop", role="builder", stage="build", paths=("src/ui",), provider="provider-a")
text = owner.text_for(work, worktree)  # for the prompt; empty when there is nothing
report = owner.judge("web-shop", change_since(worktree, base))  # .outcome, .findings, .unanswered
propose_rule(owner.rulebook, "Free the disk first.", {"role": "builder"}, "lesson/disk-full", Author("lessons", "failed twice"))
```

Below it, `select(book, request)` and `render(selection, book, max_bytes, command)` are pure, and `check_change` gets what it runs as an
argument. `propose_rule` writes a draft, once for each source, so a draft you refused does not come back.
Agents use `read SKILL [FILE]` and `run SKILL SCRIPT [ARGUMENTS]`; the text they receive has the full command. For an agent that may not run
it, `owner.text_with_files(request, project_folder, into)` writes the skills it names below `into` and the text gives those paths.

## Limits

- Two rules that contradict each other in words, without a common `topic`, are not noticed.
- It knows who typed a command only by the name of the user or `--by`. An agent that can write to `$ASTRONOUS_HOME` can write rules there:
  `guard` has to keep it out.
- Each machine reads its own copy of the folder. With workers on several machines, share it, for example with Git.
- A command check runs code of the project, as any gate does. A program that starts a session of its own survives the time limit.
- Windows reads no `#!` line: a `.py` script of a skill runs with the Python of the factory, and any other script has to be a program.
- A rulebook kept in Git and cloned on Windows can get other line ends, and then every command and script has to be allowed again. Put
  `* -text` in a `.gitattributes` beside the rules.
- Windows has no signals: a check that another program ended there counts as one that failed.
- The journal is never shortened.
- For 2 s after a file changes, each look also reads its content: a same-size edit within one tick of a coarse file clock
  (4 ms on some virtual machines) changes no name, size or time.
- Measured with 1,000 rules on one laptop, idle and busy: 1 to 4 ms to see that nothing changed, 3 to 8 ms to choose and write the text of
  one agent, 0.05 to 0.2 s for a new process to read everything. Agents were simulated by 1,000 requests in one process.
