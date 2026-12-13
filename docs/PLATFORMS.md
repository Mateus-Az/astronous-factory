# Platforms

The factory runs on **Linux** with Python 3.11 or newer, the standard library and PyYAML. Nothing else is tested.

Only Linux has run the checks (`scripts/check.sh`) and the tests. No part of the factory was run on macOS or Windows, and
no test of this repository claims it works there.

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
