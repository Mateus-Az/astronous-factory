# Modules

| Module | Package | What it does |
|---|---|---|
| `state` | `engine` | One state per request, valid transitions only, recovery after a crash, "merged" confirmed by Git |
| `engine` | `engine` | Declared flow plus facts in, actions out; a journal explains every decision |
| `coordinator` | `coordinator` | SQLite state, leased work queue and local API; a single writer |
| `worker` | `worker` | Runs on each machine: pulls work by free capacity, watches agents, returns evidence in groups |
| `workspaces` | `execution` | Prepares isolated copies of a project ahead of time and reuses what did not change |
| `adapters` | `adapters` | How to start, watch and stop each kind of agent, or any command, from configuration |
| `cli` | `cli` | The `astronous` command |
| `panel` | `interface` | Local page: what runs, why, what waits for a person, and the answer |
| `onboarding` | `interface` | Reads a project and proposes its configuration; checks that the installation is healthy |
| `decomposer` | `planning` | Splits a broad request into small slices with dependencies, file areas and a done criterion |
| `context_pack` | `planning` | Builds the context an agent receives, within a size limit |
| `usage` | `routing` | Tokens, quota and time per task, model and account; forecasts when a quota ends |
| `model_policy` | `routing` | Picks model and effort per kind of task from measured results, with fixed rules on top |
| `machines` | `routing` | Picks a machine by kind of work and measured free capacity; reports idle paid machines |
| `messaging` | `knowledge` | Messages a running agent reads without a restart, with sender, deadline and read receipt |
| `lessons` | `knowledge` | Turns a past failure into a short lesson, found by file or topic for the next request |
| `rulebook` | `knowledge` | The person's own rules and skills: who receives them, why, and which ones block |
| `collision` | `quality` | Warns when two branches change the same function or pull in opposite directions |
| `precheck` | `quality` | Checks that take seconds, before a build that takes minutes |
| `mutation` | `quality` | Breaks the protected line on purpose and requires the new test to fail |
| `roles` | `quality` | Short role texts and the verdict format |
| `visual_check` | `quality` | Compares evidence images across variants; what must appear, appears |
| `findings` | `quality` | A review finding needs proof, a second agent confirms it, and another provider can be asked |
| `evaluation` | `quality` | Scores agents on cases with a known answer and replays past requests with two configurations |
| `merge_train` | `quality` | Groups branches by risk, tests in parallel, isolates the culprit, stops at approval |
| `host` | `delivery` | Issues in and pull requests out, for a code host or a plain Git repository |
| `guard` | `safety` | Blocks a forbidden command, with the reason and an alternative |
| `loop_guard` | `safety` | Detects an agent that repeats itself or makes no progress |
| `secrets_gate` | `safety` | Finds secrets and private data in diffs, logs and repositories |
| `cleanup` | `safety` | Orphan processes, merged worktrees and old captures: list, prove safe, then remove |
| `sandbox` | `safety` | Runs an agent with only the files, network and resources its task needs |
| `output_digest` | `observability` | Shortens long output, keeps the full text in a file, never hides an error |
| `metrics` | `observability` | Where time goes, the current bottleneck, and a forecast with a range |
| `signals` | `observability` | Turns a failed build, a production error or a broken budget into one request |
| `notices` | `observability` | Tells a person what waits for an answer, once, through the channel they chose |

A module appears here before it lands; the ones in `src/` are the ones that work.
