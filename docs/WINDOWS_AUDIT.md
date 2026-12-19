# Windows audit

What native Windows 10 or 11 does otherwise than Linux, after the port. An audit of the whole of `src/` found more than a hundred places that broke there;
this page keeps only those that still differ, each with its reason and what it means for a person. The rest was fixed, and
`tests/unit/test_windows_audit.py` holds the promises that a test can show. [Platforms](PLATFORMS.md) says what was proved.

- Paths are below `src/astronous/`.
- `Proof` is the name of a test in `tests/unit/test_windows_audit.py`, without `test_`. It is an expected failure on Windows. If a change
  keeps the promise after all, the run there reports an unexpected success: remove the mark and the line of this page, and keep the test.
- `read` means that it follows from the code and from how Windows is documented, and nothing ran.

## What stays different

| # | Where | What a person sees | Why it stays | What helps | Proof |
|---|---|---|---|---|---|
| C1 | `common/files.py` | A file that another program holds open and never lets go cannot be replaced. The factory tries again for 2 s, then says which file it is | Windows does not replace an open file. A reader that ends, such as another part of the factory or a virus scan, is waited for | Close the program that holds it | `a_file_open_for_reading_can_still_be_replaced` |
| C8 | `common/groups.py` | A command that the factory stops ends at once, without time to tidy up | Windows has no request to end for a program without a window. Ctrl+Break would reach only programs with a console, and some ignore it. Ending the job object never leaves one behind | A command that must tidy up does it at its next start | `asking_a_group_to_end_lets_its_program_tidy_up` |
| A6 | `adapters/command.py` | A step that somebody ends in the task manager counts as failed, not as killed | It ends with the code 1, which is the code of an ordinary failure; nothing tells them apart. What the factory ends has the code 137 and counts as killed | Run the step again | `a_killed_step_counts_as_killed` |
| Q9 | `quality/findings/tree.py` | The same for the command that proves a finding: the finding counts as confirmed | As A6 | Ask for the review again | `a_proof_that_was_killed_proves_nothing` |
| A9 | `adapters/events.py` | An agent installed as a `.cmd` file whose own program is missing counts as work that failed, and uses an attempt | The script starts, and ends with the code it likes. A missing program, and one that misses a library, are known as not launched | Start the agent once by hand on a new machine | read |
| A3 | `adapters/steps.py` | `bash` in a gate can be the one of WSL, which does not see the programs of Windows | The factory finds a program as a terminal does, by the order of `PATH`, and the installer of WSL puts its `bash` in a system folder | Name the program, such as `[python, scripts/check.py]`, or write the path of the `bash.exe` of Git | read |
| C12 | `quality/merge_train/git.py`, `safety/cleanup/git.py`, `quality/mutation/process.py` | A Git that hangs in one of these commands is waited for | The merge train leaves Git in the terminal of the caller, where it may ask for a password; the other two have no limit of time on any system. The worker, which runs alone, ends Git with its children | Ctrl+C | read |
| I6 | `interface/onboarding/doctor.py` | `doctor` says nothing about `core.autocrlf`. In a checkout of your own, a rule that limits bytes also counts the `\r` | The factory no longer depends on it: its own clones and copies turn it off, so agents, gates and reviews see the bytes of the commit | Nothing is needed | `a_job_gets_the_bytes_of_the_commit_with_the_default_settings_of_git` |
| K9 | `knowledge/rulebook/model.py` | A rulebook kept in Git and cloned with the default settings of Git for Windows has other line ends, so a person has to allow each command and script again | A permission is for the exact bytes that run, and that is the point of it | Put `* -text` in a `.gitattributes` beside the rules | read |
| S15 | `safety/sandbox/cli.py` | Docker or Podman goes on with a job that was cancelled | As C8: the client is ended before it can remove the container | Remove the container, which is named after the sandbox; containers on Windows were not tried at all | read |
| S21 | `safety/sandbox/container.py` | A path such as `C:\work` in the arguments of a command does not exist in the container | Only the folders given to the container are translated. An argument is text: code cannot know which ones are paths | Write arguments relative to the folder of the job | read |
| S19 | `safety/cleanup/processes.py` | Cleaning ends a process that was left behind, and not its children | Windows keeps no group, and the number of a parent that ended may belong to another program by now. What the worker starts is in a job object, which ends whole | The children appear in the next audit, with no parent | read |

## Names

Windows keeps one file for two names that differ only in case, and has names that are no file at all. `common/names.py` is the one
place that knows it:

- Requests, recipients of messages, locks and deliveries are stored under a name that can be read back: a capital letter becomes
  `%` and the small one. So `A-1` is the file `%a-1.json` on Windows, and nothing changes on Linux.
- Attachments get a name as close to their own as Windows allows, and `A.png` beside `a.png` becomes `a-2.png`.
- Branches are kept in one file (`reftable`) where Git has it, 2.45 or newer. With an older Git, two branches that differ only in case
  still stop a fetch.
- Projects, machines and accounts come from the configuration, so `validate` refuses a name that cannot be a folder.

## Not proved

See [Platforms](PLATFORMS.md#what-was-not-proved-on-windows).
