# Platforms

The factory runs on **Linux** with Python 3.11 or newer, the standard library and PyYAML. Nothing else is tested.

Only Linux has run the checks (`scripts/check.sh`) and the tests. No part of the factory was run on macOS or Windows, and
no test of this repository claims it works there.

## Windows through WSL 2

WSL 2 runs a real Linux kernel, so the factory runs inside it as it does on Linux; [Install](INSTALL.md#on-windows-wsl-2)
takes a person from Windows to a running factory. WSL 1 is not enough: its kernel reports 4.4 and has no `pidfd_open`,
which `adapters/process` uses to follow and end an agent's process. `astronous doctor` names the version it finds, and warns
about a home or a project folder under `/mnt/`: every read there crosses into Windows, and file modes are invented.

| Part | State |
|---|---|
| `doctor` says WSL 2, warns about WSL 1 and about `/mnt/` | proved with made-up kernel releases and folders, `tests/unit/test_onboarding_doctor.py` |
| The guide in [Install](INSTALL.md#on-windows-wsl-2) | written from the WSL and Windows documentation; not run on a Windows machine here |
| WSL 2 on the Windows runner of GitHub | `.github/workflows/wsl.yml` installs Ubuntu 24.04 on WSL 2, copies the checkout into the Linux home, runs `scripts/check.sh`, asks `doctor` for `WSL 2` and for the `wsl-path` warning from the checkout under `/mnt/`, turns on systemd in `/etc/wsl.conf` and enables the units of `packaging/`. The runner is `windows-2025`. The workflow had not run when this page was written, so this row proves nothing yet |

What was not proved: real Windows hardware; the panel opened in a Windows browser; the pass of the workflow above; a
project that builds only with Windows tools, which waits for the native port; and WSL 1 on purpose, where the warning is
tested and the failure is not.

## What ties it to Linux

| Need | Where |
|---|---|
| `fcntl` file locks | `common.files`, `coordinator`, `quality/merge_train`, `quality/evaluation`, `execution/workspaces`, `safety/cleanup`, `worker` |
| `/proc`, `pidfd_open`, `CLOCK_BOOTTIME` | `adapters`, `engine/state`, `worker`, `safety/cleanup`, `safety/sandbox` |
| POSIX process groups (`killpg`, `getpgrp`, `start_new_session`) | `adapters`, `observability`, `quality/{evaluation,findings,merge_train,mutation}`, `knowledge/rulebook`, `safety/{cleanup,sandbox}`, `execution/workspaces`, `delivery/host`, `interface/onboarding`, `worker` |
| `systemd-run`, `bash`, `ps` | `adapters`, `safety/{cleanup,guard,sandbox}` |

## What would probably port

The libraries that only read and write files and call `git` have no Linux call of their own: `planning`, `routing`,
`knowledge/lessons`, `knowledge/messaging`, `observability/metrics`, `observability/signals`, `quality/precheck`,
`quality/collision`, `quality/roles`, `safety/guard`, `safety/secrets_gate`. They still import `common.files`, which needs
`fcntl`, so on Windows they fail at import. That is a judgement from reading the code, not a result.

## Rules for new code

- Give `encoding="utf-8"` to every call that reads the output of `git` or of another program; the locale is not UTF-8 everywhere.
- Do not add a Linux-only call where a portable one is as short; where it cannot be avoided, name it in the table above.
