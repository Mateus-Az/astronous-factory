# cli

Packages `astronous.cli` (the `astronous` command) and `astronous.config` (`astronous.yaml`). The command checks the configuration, starts
the processes and asks the coordinator over HTTP. It takes no decision about a request and opens no database.

## Commands

| Command | What it does |
|---|---|
| `init` | Writes `astronous.yaml` and two secrets (mode 0600) in `$ASTRONOUS_HOME`. Replaces nothing |
| `validate [FILE]` | Lists every problem of the configuration with its line; a profile area or a rule path that matches no file of a local repository is a warning |
| `simulate PROJECT [--requests N] [--fail JOB]` | Shows each decision for pretend requests |
| `start` | Runs the coordinator until it is interrupted |
| `worker MACHINE [--url URL] [--secret FILE]` | Runs the worker of one machine; it needs no `astronous.yaml` |
| `submit PROJECT TITLE --done-when TEXT` | Sends a request; give `--done-when` once per criterion. Also `--text` (`-` reads standard input), `--area`, `--after`, `--priority`, `--risk`, `--hold` (parks it in the `backlog`, so that it starts only once released), `--id`. Without `--area` it warns that the request runs one at a time with the others without areas |
| `edit REQUEST` | Changes a queued or parked request before any of its work was ordered: `--text` (`-` reads standard input), `--done-when`, `--area`, `--after`, `--risk`, `--by`. A repeatable option replaces the whole list; `--area ""` or `--after ""` empties it |
| `note REQUEST TEXT` | Adds what you learned after sending it, with `--by`: the agents of the request get it, `status` and `why` show it |
| `cancel REQUEST --reason TEXT` | Gives up on it; its agents are stopped |
| `hold REQUEST --reason TEXT [--by NAME]` | Parks a request whose work has not started, in the `backlog`: it never starts until released. Refused once work started or the request ended |
| `release REQUEST [--by NAME]` | Sends a parked request back to the `queue`, where it starts as soon as there is room |
| `status [REQUEST]`, `status --project P --stage S` | The factory, one request, or a list |
| `why REQUEST` | Every decision about it: rule, facts and reason |
| `replay REQUEST` | Decides again from the stored facts and names every decision that would come out differently now |
| `prompt REQUEST --role ROLE [--provider P] [--sizes]` | Prints the prompt that an agent of this role would get now; `--sizes` prints the bytes of each part instead. Orders nothing, see [worker](worker.md#preview-of-a-prompt) |
| `questions`, `answer ID ANSWER --basis B` | What waits for a person, and the answer |
| `pause`, `resume` `account\|machine\|project NAME --reason TEXT` | No new work there; what runs goes on |
| `reload` | Checks the file again and uses it if nothing is wrong |
| `activate FLOW` | Lets a changed flow decide, as it is in the file now |

Commands of a module, with its own options, help and exit codes; `cli/forwarded.py` only passes the arguments on:

| Command | Module |
|---|---|
| `rules`, `skills` | [rulebook](rulebook.md): what every agent has to follow or can look up, in your words |
| `add PATH`, `check PATH`, `doctor` | [onboarding](onboarding.md): propose and prove the configuration of a project, check the installation |
| `panel` | [panel](panel.md): the local web page |
| `findings`, `evaluation`, `sandbox`, `workspaces` | [findings](findings.md), [evaluation](evaluation.md), [sandbox](sandbox.md), [workspaces](workspaces.md) |
| `usage`, `metrics`, `lessons` | [usage](usage.md), [metrics](metrics.md), [lessons](lessons.md): what work costs, where time goes, what past failures teach |
| `precheck`, `mutation`, `collision` | [precheck](precheck.md), [mutation](mutation.md), [collision](collision.md): checks of a change |
| `cleanup` | [cleanup](cleanup.md): what is left over |
| `host`, `notices`, `signals` | [host](host.md), [notices](notices.md), [signals](signals.md) |

`--json` prints the answer as data. Exit codes: 0 done, 1 refused with the reason on standard error, 2 wrong usage, 130 interrupted.

- **`submit` twice is safe.** Each request carries a key. When the answer is lost, the error shows the `--id` that repeats it without a
  second request.
- **`submit --attach FILE`** sends a file with the request, such as a screenshot or a log; its agents get a copy. Repeatable, up to
  20 files of 10 MiB each.
- **An answer is about what was shown.** `questions` prints the `--basis`, usually a commit. If the work changed, the coordinator refuses.
- **`status`, `pause` and the others read only the `factory` section**, so they work while the rest of the file is being edited.

## Windows

- Ctrl+C or Ctrl+Break stops `start`, `worker` and the panel in order. Windows delivers no SIGTERM.
- Output is UTF-8 whatever the code page of the console is.
- `common.groups.Group` finds the program of a command through `PATH` and `PATHEXT`, so `npm` finds `npm.cmd`. It refuses to give a
  `.cmd` or `.bat` file an argument with `& | < > ^ %` or a line break, because `cmd` would read it as a command.
- `init` makes a `secrets` folder that only its owner, the system and administrators open (Python 3.11.10, 3.12.4 or newer).

## Simulate

Runs the real `decide`, the real configuration and the coordinator's own placement over a pretend world: agents deliver, checks pass,
people approve, every machine is connected and every account has quota. `--fail gate|reviewer|tests|evidence` makes the first result of
that job a bad one, to see the way back. It starts no process and opens no connection. Lengths of time are assumed, so it answers "which
way, where and why", never "how long".

## Configuration package

```python
from astronous.config import Busy, difference, load
loaded = load(path)                          # ConfigError with every problem, one per line
loaded.configuration.projects["web-shop"]    # immutable values: seconds, bytes, tuples
difference(active, new, Busy(accounts=...))  # changes, refusals, what needs a restart
```

| File | Does |
|---|---|
| `document` | YAML to values that remember their line; refuses repeated keys and aliases |
| `resolve` | `defaults` and `extends` |
| `reader`, `sections`, `units` | Typed values out of each section |
| `flows` | Assembles each flow; the engine judges it |
| `rules` | Gives `rules.<module>` to the parser of that module |
| `checks` | What sections must agree on, and which profile areas and rule paths name no file of a project this machine has |
| `loader` | Reads `astronous.yaml` and the files it points to |
| `reload` | Difference between two configurations |
| `platform` | What differs on Windows: how to stop, and whether a port may be shared |

All keys: [CONFIGURATION.md](../CONFIGURATION.md).

## Limits

- A profile area or a rule path is compared with a project only when its `repository` is a folder on this machine; a repository that is only a URL is taken as written.
- `validate` reads the rulebook next to the configuration file: its `folder` setting, else `rulebook/`, to check the rules and skills there.
- Settings of `cleanup`, `lessons`, `loop_guard`, `merge_train`, `messaging`, `metrics`, `mutation`, `output_digest`, `precheck`, `roles`,
  `secrets_gate` and `usage` are accepted as written; their modules check them when they start.
- On Windows `validate` reads the access list of a secret, because the mode of a file says nothing there. This account, the system and the
  administrators may be in it; anybody else is refused, and the message has the `icacls` command that removes them.
- A flow reports its first defect only; every other section reports all.
- `--by` is a name, not a proof: whoever can read the operator's secret can use any. Run agents as another system user.
