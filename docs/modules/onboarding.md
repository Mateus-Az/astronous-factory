# onboarding

Package `astronous.interface.onboarding`. Reads a project **without running anything from it**, proposes a commented configuration
with the reason and a confidence for every line, asks only what it could not find, and writes only after a yes. Also proves the
proposal (`check`) and checks the installation (`doctor`).

## Five minutes

Make a small project to try it on (a Makefile with a test target, and a migration folder):

```sh
mkdir -p web-shop/db/migrate
printf 'test:\n\t@echo tests pass\n' > web-shop/Makefile
touch web-shop/db/migrate/001_users.sql
```

Read it and see the proposal. Nothing is written:

```sh
astronous add web-shop --repository ssh://git.example/web-shop.git
```

Every line of the proposal ends with why it is there and how sure the reading was, for example
`test: [make, -C, ., test]  # the Makefile has a test target (confidence 0.70)`. Add it to your configuration, which is created with
safe defaults if you have none (accounts start disabled; a person enables them):

```sh
astronous add web-shop --repository ssh://git.example/web-shop.git --yes
```

Prove that the commands work, in a temporary copy of the project. Without `--allow-run` it only lists what it would run:

```sh
astronous check web-shop --allow-run
```

Check the installation. The first configuration names a placeholder agent program, so this ends with one fix to make
(edit `adapters.my-agent.start`):

```sh
astronous doctor # exits 1
```

Then `astronous validate` and `astronous start`.

## Commands

| Command | What it does | Writes |
|---|---|---|
| `add PATH` | Reads the folder, prints the proposal, asks what is missing | `astronous.yaml`, only with `--yes` or a typed yes |
| `check PATH` | Lists the commands of the proposal; with `--allow-run` runs them in a temporary copy | nothing in the project |
| `doctor` | Python, Git, agent programs, logins, disk, clock, port, folders, [`allowed_commands`](adapters.md) of each adapter; one fix per problem | nothing |

Flags that answer a question, so scripts never wait: `--name`, `--repository`, `--base`, and `--configure`, `--build`, `--lint`,
`--test` (a command as you would type it; it is split into arguments and no shell reads it). `--config FILE` and `--stacks DIR` change
the files used. `--no-input` never asks. `--json` prints data. `doctor` also takes `--home DIR`.

Exit codes: 0 done, 1 refused or a check failed, 2 wrong usage, 3 a fact is missing and nobody answered, 130 interrupted.

## What it recognises

- **Languages and stacks**: Python, Node.js and TypeScript, Java and Kotlin, Go, Rust, C and C++, .NET, a game project (Unity,
  Unreal; it knows no build command for an engine, so it asks, or you add a stack file for yours), and "a Makefile or scripts" when nothing else fits.
- **Package manager** (from lock files), **build, lint and test commands** (from the project's own scripts and configuration).
- **Build wrappers**: when the project ships `mvnw` or `gradlew` (`mvnw.cmd` or `gradlew.bat` on Windows) in the folder of the
  component, the proposal runs that script instead of the system `mvn` or `gradle` (which may be missing or of another version), and
  the comment on the line says why. A project without the wrapper keeps the system tool.
- **Windows support**: platform differences stay in `interface.onboarding.platform`. On Windows, `doctor` detects `.cmd` shims
  installed by `npm` and prints Windows fix commands (`winget`, `Get-PSDrive`, `Get-Date`, `w32tm`, `netstat`, `icacls`), `add`
  proposes `python`, `gradlew.bat`, `mvnw.cmd` and `scripts/check.ps1`, and `check` runs commands in a `common.groups.Group`.
- **Monorepos**: each folder with its own marker is a component; a workspace root that declares its members covers them.
- **Size**, **risky areas** (migrations, secrets, deployment) which become `profiles`, **continuous integration** and **agent
  instructions** already in the project.

Only names, sizes and the first 64 KB of a few small files are read. Links are never followed. At most 20,000 files, 8 levels deep.

## A new stack is a file

Put a `.yaml` file in a folder and pass `--stacks DIR`. A stack with the name of a packaged one replaces it. No code changes.

```yaml
name: elixir
label: Elixir
markers: [mix.exs]            # file names or patterns that mark a folder as this stack
extensions: [.ex, .exs]       # counted for the language list
commands:
  test:                       # configure, build, lint or test; the first candidate that applies wins
    - {argv: [mix, test], file: mix.exs, confidence: 0.9, reason: mix.exs is present}
```

| Key | Meaning |
|---|---|
| `markers` | Patterns (`*` one folder, `**` any depth) of files that mark a component; `a/b` markers match by suffix |
| `fallback` | Used only in a folder where no other stack matched |
| `managers`, `default_manager` | Lock file to package manager name; `{pm}` in an argument is replaced, `{dir_args}` expands to the manager's flag for a folder |
| `aggregates` | `{file, contains}`: a root that holds its members, so they are not separate components |
| `prepare_for_test` | Kinds that must run before the tests in the tests gate (C++: configure, build) |
| `gate` | `cpu`, `memory_gb`, `timeout_minutes` suggested for its gates |
| `note` | Shown with the findings |
| candidate `argv` | Arguments; `{dir}` is the component folder (`.` at the root) |
| candidate `file` | Pattern relative to the component; with `contains` the text must hold it, with `script` the `package.json` must define it, with `manager` that manager must be the one found |
| candidate `platforms` | Optional list (`posix`, `windows`) restricting the candidate to matching platforms |
| candidate `confidence`, `reason` | Printed in the comment on the line |

A broken stack file is refused with its name and the key.

## What it writes

Gates `<project>-fast` (configure, build, lint) and `<project>-tests` (what the tests need, then the tests), and the project with its
repository, base branch, gates and profiles. In a file that exists it adds inside `gates:` and `projects:`, keeps your comments, never
replaces a name, and refuses to write unless the real validator accepts the result. Two `add` at once both end up in the file
(one lock). A new file is also given its two secrets, mode 0600.

## Limits

- `check` runs in a temporary copy without Git data or ignored folders (`node_modules`, `build`, ...). A project whose tests need
  installed dependencies must have them on the machine, or the check reports them missing. At most 20,000 files and 200 MB are copied.
- Each command gets 300 s by default (`--timeout`); output is cut at 8 MB and only its end is kept.
- Commands in a copy see only a minimal environment (`PATH`, `LANG`, `LC_ALL`, `TZ` on POSIX; on Windows `PATH` and
  the variables every program there needs, such as `SYSTEMROOT`, `TEMP` and `PROGRAMFILES`), a private `HOME` (on Windows also
  `USERPROFILE`, `APPDATA` and `LOCALAPPDATA`) and `CI=1`.
- `doctor` cannot tell a login that expired from one that works: it checks that the account's folder exists and has content, and never
  reads inside it.
- The merge needs a block-style `gates:` and `projects:` with two-space indentation.
- The package manager of a monorepo is the one found in each component's folder, not the root's.
