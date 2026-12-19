# Platforms

The factory runs on **Linux** and on **Windows 10 or 11**, with Python 3.11 or newer, the standard library and PyYAML. Windows also needs
Git for Windows. macOS is not tested.

| System | What runs the tests |
|---|---|
| Linux | `scripts/check.sh` and the unit, integration and end-to-end tests, on every change |
| Windows Server 2025 | `.github/workflows/windows.yml`: every unit, integration and end-to-end test with Python 3.14, and the installed wheel with Python 3.11 and 3.14, on every push |

`scripts/check.sh` runs `mypy` twice, the second time as Windows (`--platform win32`), so a call that Windows lacks is found on Linux too.

## Windows

### What was proved there

| Promise | Proof |
|---|---|
| A request enters, an agent of the test builds it, the gate and the review pass, a person approves, and it reaches `main` | `tests/e2e/test_journeys.py`, with the real command line, coordinator, worker and Git; the agent is a script |
| A red gate, a refused review, a person who refuses, two branches in conflict and a plan in slices go the same way as on Linux | `tests/e2e/test_journeys.py` |
| An agent that dies, a worker or a coordinator that is ended, and a disk that refuses files lose no work | `tests/e2e/test_failures.py`, `tests/integration/test_journey.py` |
| 16 requests on two workers land once each, with the coordinator ended in the middle | `tests/e2e/test_load.py` |
| Every command of [Walkthrough](WALKTHROUGH.md), typed in Git Bash, prints what the page shows | `tests/e2e/test_walkthrough.py` |
| The wheel installs in a new environment, and the installed copy delivers a change to `main` | `scripts/check_wheel.py` |
| `init`, `add`, `check`, `doctor` and `validate` in PowerShell, and the tasks of Task Scheduler | `tests/unit/test_onboarding_guide.py`, `tests/unit/test_windows_tasks.py` |

### What was not proved on Windows

- Real agent programs and accounts. The agent of the tests is a script; agents installed by npm as `.cmd` files were tried with made-up ones.
- Windows 10 and 11 themselves, and a user without administrator rights: the runner is Windows Server 2025, as administrator and with
  long paths on. Long paths off was not tried.
- Python 3.12 and 3.13, and the whole suite with 3.11, where only the wheel ran.
- A worker that restarts after somebody set the clock.
- Containers (Docker, Podman) as a sandbox. Windows has no other sandbox here: agents run as the user of the worker.
- The login window of Git for Windows, a push to a code host, and a message that a person saw on the desktop: the program that shows it
  ended well.
- More than two workers and 16 requests. [Scale](SCALE.md) was measured on Linux.

What Windows does otherwise, and why, is in [Windows audit](WINDOWS_AUDIT.md).

### How the parts differ

| Need | Linux | Windows |
|---|---|---|
| End a program with its children (`common.groups`) | process group | job object, which also ends them when the factory is gone |
| Follow an agent across a restart (`adapters`) | `/proc`, `pidfd`, a session | a wrapper with a job object, the start time and the boot |
| Lock a file (`common.locks`) | `fcntl` | `msvcrt` |
| Find and start a program (`common.commands`) | the system does | by `PATH` and `PATHEXT`, never in the current folder; arguments that `cmd` would run are refused |
| Names of files (`common.names`) | as they are | capital letters and refused characters are written another way |
| A private secret (`common.access`) | mode `600` | access list |
| Data kept | `~/.astronous` | `%USERPROFILE%\.astronous` |

## Windows through WSL 2

The factory needs no WSL on Windows. It is there for a project that builds only on Linux. WSL 2 runs a real Linux kernel, so the factory runs inside it as it does on Linux; [Install](INSTALL.md#on-windows-wsl-2)
takes a person from Windows to a running factory. WSL 1 is not enough: its kernel reports 4.4 and has no `pidfd_open`,
which `adapters/process` uses to follow and end an agent's process. `astronous doctor` names the version it finds, and warns
about a home or a project folder under `/mnt/`: every read there crosses into Windows, and file modes are invented.

| Part | State |
|---|---|
| `doctor` says WSL 2, warns about WSL 1 and about `/mnt/` | proved with made-up kernel releases and folders, `tests/unit/test_onboarding_doctor.py` |
| The guide in [Install](INSTALL.md#on-windows-wsl-2) | written from the WSL and Windows documentation; not run on a Windows machine here |
| WSL 2 on the Windows runner of GitHub | `.github/workflows/wsl.yml` installs Ubuntu 24.04 on WSL 2, copies the checkout into the Linux home, runs `scripts/check.sh`, asks `doctor` for `WSL 2` and for the `wsl-path` warning from the checkout under `/mnt/`, turns on systemd in `/etc/wsl.conf` and enables the units of `packaging/`. The runner is `windows-2025`. The workflow had not run when this page was written, so this row proves nothing yet |

What was not proved: real Windows hardware; the panel opened in a Windows browser; the pass of the workflow above; and WSL 1
on purpose, where the warning is tested and the failure is not.

## Rules for new code

- Give `encoding="utf-8"` to every call that reads the output of `git` or of another program; the locale is not UTF-8 everywhere.
- Use `common.locks` for file locks and `common.groups.Group` to start and end a program with its children.
- Keep `sys.platform` checks at the edge, in one small module, never spread over the logic.
- Do not add a Linux-only call where a portable one is as short; where it cannot be avoided, give Windows its own way
  of the same promise and a test for it.
- Start a program through `common.programs` or `common.groups`, write a command for a person with `common.commands.shown`, and turn a
  name somebody chose into a file with `common.names`.
- Write text that a program reads with `newline="\n"`.
- Skip a test on Windows only when it is about something Windows does not have, with `"reason: ..."`, and give the Windows way of the
  promise its own test.
