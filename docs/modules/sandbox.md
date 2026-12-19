# sandbox

Runs a command with only the files, network and resources its task needs, and writes down what was really enforced. An
agent runs code of other people and reads text nobody checked, so this module assumes that it will be tricked.
What is protected, from whom, and what is not: [THREAT_MODEL.md](../THREAT_MODEL.md).

## Use it in five minutes

It needs Linux and `bwrap` (package `bubblewrap`). Run this in any empty folder:

```sh
sandbox() { python -m astronous.safety.sandbox "$@"; }
sandbox status                                                    # what this machine can enforce
mkdir -p web-shop && cd web-shop
sandbox run --role builder --evidence ../evidence.json -- sh -c 'echo built > result.txt; ls -A ~'
cat result.txt                                                    # the workspace changed; the home it saw was empty
sandbox run --role reviewer -- sh -c 'cat result.txt; rm result.txt'     # a reviewer reads and cannot write
cat ../evidence.json                                              # level, protections, grants, limits, exit code
```

A command that needs a service gets that host and no other:

```sh
sandbox run --role builder --host api.example.com -- curl https://api.example.com/
```

Everything after `--` runs inside, so the command works as a prefix for any agent or build.

| Exit code | Meaning |
|---|---|
| of the command | It ended by itself; 128 + signal when a signal ended it |
| 124 | A limit of time, disk or memory ended it |
| 125 | The sandbox refused and started nothing; the message says why |

## What the command gets

| Thing | Inside |
|---|---|
| Workspace | Same path as outside. Writable for a builder, read only for a reviewer |
| Toolchain | `/usr`, libraries and certificates, read only. Add folders such as a language toolchain in `toolchain` |
| Home, `/tmp`, `/dev/shm` | Empty, in memory, with a size, gone at the end |
| Variables | `PATH`, `LANG`, `LC_*`, `TERM`, `TZ`, and the ones the task grants by name |
| Network | Closed, or a proxy in `HTTPS_PROXY` that opens the listed hosts (`name`, `name:port`, `*.name`; port 443 by default) |
| Anything else | Does not exist |

`--read PATH`, `--write PATH`, `--host HOST` and `--env NAME` add one grant each. The home directory as a whole and
places that hold credentials are refused even when a task asks for them.

## Levels and backends

| Level | Promise |
|---|---|
| `strict` | `isolated`, and memory, processor and number of processes are limited for the sum of everything it starts |
| `isolated` | Files that were not granted are invisible, only listed hosts answer, nothing outlives the command |
| `plain` | Clean variables, time, output and limits per process. It hides no file and closes no network |

Nothing runs below `minimum`; the default is `isolated`. `--minimum` and the API can raise it for one task and never lower it.
Each backend is tried with a harmless command before it is trusted, and the strongest one that works is used.

| Backend | Level | Needs |
|---|---|---|
| `bubblewrap+scope` | strict | `bwrap` 0.8 or later, and a user session of systemd 254 or later that controls cpu, memory and processes |
| `podman`, `docker` | strict | `container.image` already on the machine; it is never downloaded. Docker does not end a run when the sandbox itself is killed, and the evidence says so |
| `bubblewrap` | isolated | `bwrap`; memory is limited per process only |
| `plain+scope` | plain | Limits and cleanup, no isolation |
| `plain` | plain | Nothing |

With a container, the image is the toolchain: it must hold the tools of the task, and `python3` when hosts are listed.

## Settings

`$ASTRONOUS_HOME/config/sandbox.yaml`, over [defaults.yaml](../../src/astronous/safety/sandbox/defaults.yaml). Unknown keys are errors.

```yaml
minimum: strict
toolchain: [/usr, /bin, /lib, /lib64, /etc/ld.so.cache, /etc/pki/tls/certs, /opt/toolchain]   # replaces the list
limits: {memory: 8GB, time: 1h}
roles:
  builder: {hosts: [api.example.com]}
  tester: {workspace: write, hosts: [], limits: {cpu: 2}}
```

`protected` lists paths of a writable workspace that stay read only. By default they are the Git settings and hooks, because Git
on the host would run what they say. One that did not exist cannot be covered; if the command creates it, the evidence
lists it in `protected_created` and the caller must not run Git there.

## In the running factory

`machines.<name>.sandbox: isolated` (or `strict`) in `astronous.yaml` puts it in front of every agent, every check step and every command
that proves a finding. It is off by default, because an agent needs two things that only you know. Put them in
`$ASTRONOUS_HOME/config/sandbox.yaml` on that machine:

- `roles.builder.hosts` and `roles.reviewer.hosts`: the service the agent talks to. Without them it cannot answer.
- `toolchain`: the folder of the agent's program when it is not under `/usr`, and the dependencies a check expects.

| Who | Role | Gets |
|---|---|---|
| Builder | `builder` | Its tree and its outbox to write, the `home` of its account, the variables of its adapter |
| Reviewer | `reviewer` | The same, with the tree read only |
| Check steps, proof of a finding | `tester` | The tree; no service and no login |

The result of every job says what was enforced, and `astronous status REQUEST` shows it: `strict`, `isolated`, `plain`, or `none` for a
machine without a sandbox. A sandbox that cannot start is a fault of the machine: the attempt does not count against the work.

## From Python

```python
import sys
from pathlib import Path
from astronous.safety.sandbox import Level, Sandbox, Streams, Task, load_config

sandbox = Sandbox(load_config())
task = Task("builder", Path("web-shop"), ("make", "test"))
evidence = sandbox.run(task, Streams(sys.stdout.buffer, sys.stderr.buffer), Level.STRICT)
```

`run` blocks its thread until everything the command started has ended. Runs in parallel threads are safe.

## How it works

| File | Responsibility |
|---|---|
| `sandbox.py` | Order of one run, and the evidence |
| `machine.py` | Tries the backends and ranks them |
| `grants.py`, `environment.py`, `hosts.py` | Decide paths, variables and hosts |
| `bubblewrap.py`, `container.py`, `scope.py`, `plain.py` | Translate a decided plan into a command |
| `gate.py`, `relay.py` | The proxy outside, and the piece inside that reaches it through a Unix socket |
| `supervise.py`, `disk.py`, `launcher.py` | Output, time, disk, and limits per process |

## Limits

- Disk is measured every two seconds or more, so a fast writer can pass the limit before it is ended. One file never passes it.
- Only HTTPS and other clients that use `CONNECT` leave through the gate. Plain HTTP gets an answer that says so.
- `disk`, `memory` and `time` each end the whole run. An exhausted process or open file limit only makes the call fail.
- A container ended for memory reports exit code 137 and not `stopped: memory`.
- Programs that build their own sandbox with user namespaces, such as some browsers, must turn it off inside.
- The path of the toolchain in `PATH` passes as it is, so the name of the user can be visible in it.
- When the sandbox itself is killed, its small private folder stays in the temporary directory. It can hold variables of a
  container run, and only its owner can read it.
- macOS and Windows have only the `plain` backend or a container. `plain` is tested on Windows; a container there is not, nor is anything on
  macOS. On Windows only the folders given to a container are translated, so a path such as `C:\work` in an argument does not exist in it, and a
  cancelled run leaves its container going.
