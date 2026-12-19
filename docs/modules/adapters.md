# adapters

Package `astronous.adapters`. Starts, finds again, observes and stops one piece of work on this machine: an agent of any provider, or the
steps of a gate. It reports what happened. It does not decide whether the work is good, too slow or too quiet, and it knows no provider
by name.

## Configuration

An adapter is an entry of `adapters` in `astronous.yaml`. A new kind of agent needs no code.

```yaml
adapters:
  agent-events:
    start: [agent-cli, run, --json, --model, "{model}"]   # a list of arguments; no shell reads it
    resume: [agent-cli, resume, "{session}", --json, --model, "{model}"]   # optional; without it every attempt starts fresh
    input: stdin                                          # stdin | file (then use {input_file}) | argument (added last)
    environment: {AGENT_CLI_HOME: "{account_home}"}
    events: json_lines                                    # json_lines | none
    session: {field: session_id}                          # a dot goes into a nested object: error.code
    ended: {event: {type: result}}                        # gone without this event = crash, even with exit code 0
    quota: {event: {type: error, code: usage_limit}, reset_field: resets_at, pause: 1h}
    login: {event: {type: error, code: unauthorized}}     # no pause: lasts until a person resumes the account
    usage: {event: {type: result}, field: usage}
    silence: 20m                                          # ended when it writes nothing for this long
    first_output: 3m                                      # optional; ended when it has written nothing since it started
  agent-text:
    start: [other-agent, --prompt-file, "{input_file}"]
    input: file
    events: none
    quota: {exit: [75], error_output: "usage limit reached", pause: 1h}
```

`silence` has to be long, because a working agent may wait a long time for one command. `first_output` catches a program that hangs while
it starts: it applies only until the first byte on standard output or standard error, and from then on only `silence` counts. Either way
the cause is `silence`; the reason of a `first_output` end says that nothing was ever written. A message that the program or the `wrap` of
the machine prints while starting is a first byte too. After a worker restart, both limits count again from the moment it attaches.

### Agents that may run only some commands

Optional. `allowed_commands` mirrors the allow-list or sandbox of the agent program: the command prefixes it lets an agent run, `[]` for
none. Without the key, an agent may run any command.

```yaml
    allowed_commands: [git, npm run]
```

The factory changes nothing in the program; it reads this to know what reaches the agent. An entry covers a command that is equal to it or
goes on after a space. When no entry covers the command that reads skills, or the one that reads messages, the
[worker](worker.md) delivers those as plain files, and `astronous doctor` names the exact entries to add.

### Reading the quota

Optional. It says how much of an account is used *before* the provider refuses; the coordinator chooses the account with it.

```yaml
    quota_reading:
      command: [agent-cli, limits, --json]   # optional; a list of arguments, with {account_home} as the only placeholder
      every: 10m                             # pause between two runs for one account, 1m or more
      windows:                               # names are yours; `limits.week` of an account refers to one
        week: {used: weekly.used_percent, resets: weekly.resets_at, length: 7d}
        short: {event: {type: limits, window: five_hour}, used: utilization, full: 1, resets: resets_at}
```

- `used`* is the field with the used share, as a number or a text such as `47%`. `full` is what it says when all is used: `100`, or `1` for a
  fraction. `resets` is the time of the renewal, in the forms `reset_field` accepts. `event` limits a window to the events with these fields.
- `length` is the time from one renewal to the next, such as `5h` or `7d`. With it, `status` tells the pace from the first reading on. A
  worker of a release without this key refuses the adapter, so update the workers first.
- With `command`, the worker runs the program once per enabled account, without a shell, with the variables of `environment`, 30 seconds to
  answer and one at a time. It prints one JSON object or one per line. It runs outside the sandbox, because a person declared it.
- The events of the agents are read with the same `windows`, also without `command`; that needs `events: json_lines`.
- A field that is missing or is no number is no reading, never zero. A program that fails is logged and asked again after `every`.

Name in `resume` what `start` chooses, `{model}` and `{effort}`: after a failed round [model_policy](model_policy.md) may ask for a
stronger one, and a conversation that cannot change it is left behind for a new one.

Placeholders: `{model} {effort} {session} {account_home} {input_file}`, `{variant}` in the steps of a gate, and `{memory}` (bytes) in the
`wrap` of a machine. A placeholder without a value for a job is an error, not an empty argument. `parse_definition(name, settings)` raises
one `ConfigError` with every problem, one per line.

`command` is built in and is not declared. It runs the steps of a gate in order; a step that names `{variant}` runs once for each. When one
fails, its other variants still run and the later steps are listed as `skipped`.

## How it works

1. **One process group.** A constant `sh` wrapper receives the command as arguments, records who it is, runs the command, writes its exit
   code and then ends whatever the command left in the group. `stop` sends SIGTERM, waits 15 s and sends SIGKILL to the group.
2. **Never twice.** The folder of a process is created once. `attach` finds a process by number, start time and boot id, so a reused number
   is not adopted. If the command never began, `attach` makes sure that it never will.
3. **Survives the worker.** Input and output are files. An exit while no worker was looking is read later.
4. **Quota is never read from prose.** Only a declared event counts, or a declared exit code together with its error output. An agent may
   write about limits without pausing its account.
5. **Clean environment.** A job receives a short list of variables (`PATH`, `HOME`, language, temporary folder, session bus), those its
   adapter declares, and those the worker adds. Secrets of the factory are never in it.

| `cause` | Meaning |
|---|---|
| `ok` | Exit code 0, and the `ended` event when one is declared |
| `exit` | Another exit code; for `command`, a step that failed |
| `crash` | Killed, or gone without its `ended` event |
| `launch` | The program or a step could not be started |
| `quota`, `login` | The provider refused; the observation says for how long |

## API

`AgentAdapter(definition, environ)` and `CommandAdapter(environ)` have the same four methods: `start(assignment, folder) -> Handle`,
`attach(folder) -> Handle | None`, `observe(handle) -> Observation` and `stop(handle)`. `tests/unit/test_adapters_contract.py` runs the same
tests on every one of them; a new class joins by adding one test case there.

## Limits

- On Linux it uses `/proc` and `pidfd`. On Windows a small wrapper starts the agent in a job object, and the start time of the wrapper and
  the boot of the computer tell it from another process with the same number. macOS is not supported.
- On Windows a stopped agent ends at once: there is no polite signal for a program without a window.
- A child that moves itself to another session leaves the group. A scope or a container in `wrap` contains it; otherwise `cleanup` finds it.
- With a container client as `wrap`, SIGKILL ends the client and not the container.
- `input: argument` is limited by the system: about 128 KB on Linux, 32,766 characters of the whole command on Windows, and 8,190 for an agent
  that is a `.cmd` file, which also takes none of `& | < > ^ %` and no line break. Use `input: stdin` there. An event line above 1 MB is skipped.
- Agents run as the user of the worker, so they can read that user's files. Run the worker as a separate user to prevent it.
