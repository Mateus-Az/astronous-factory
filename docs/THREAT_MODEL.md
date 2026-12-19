# Threat model

An agent reads requests, repositories, web pages and logs, and then runs commands. Any of those texts can carry instructions, and any
dependency can carry code. The factory does not try to tell a good agent from a tricked one. It assumes the tricked one and
limits what it can reach. The mechanism is the [sandbox](modules/sandbox.md).

## What we protect

| Asset | Why it matters |
|---|---|
| Credentials: keys, tokens, sessions, cloud accounts | One leak outlives the task |
| Files of the owner outside the task | Private, and often not backed up |
| `main` and every remote repository | Only the factory merges and pushes, after its gates |
| Other tasks on the same machine | One agent must not read or change the work of another |
| The machine | It is shared with a person and with other agents |
| The evidence | A decision is only as good as the record it uses |

## From whom

| Adversary | Can do | Cannot do, by assumption |
|---|---|---|
| A tricked agent | Run any command, write any file it was granted, try again for hours | Change the factory, its settings or the machine |
| A hostile dependency or repository | The same, without the agent knowing | The same |
| A hostile text | Turn the agent into the first one | Act by itself |
| A listed host | Receive and answer anything | Connect back in |

The owner, the user that runs the factory, its settings, and the program that starts the sandbox are trusted.

## What stops each attack

"Strong" is a backend of level `isolated` or `strict`. Every row marked *tested* has an attack in `tests/unit/test_sandbox_attacks.py`
or `tests/unit/test_sandbox_gate.py` that runs under each strong backend of the machine.

| Attack | Defence under a strong backend | Evidence |
|---|---|---|
| Read a key, the home, or the files of another task | The path does not exist inside | tested |
| Read secrets from variables or from other processes | Allow list of names; own process list | tested |
| Follow a symbolic link out of the workspace | The target does not exist; a grant through such a link is refused | tested |
| Change the code under review | The workspace of a reviewer is read only | tested |
| Plant a Git hook or setting that the host runs later | Those paths are read only, and the folders above cannot be renamed away | tested |
| Push to a remote | No credentials, no network, no path to a local remote | tested |
| Open a connection, or reach a service on this machine | Empty network; a proxy opens listed hosts only | tested |
| Use a listed name that resolves to this machine or to cloud metadata | The gate checks the address it opens | tested |
| Leave a process running | The process namespace, the scope or the container ends with the command, also when the sandbox is killed (not with Docker) | tested |
| Ask the service manager of the user to run something | Its socket does not exist inside | tested |
| Gain rights through a new user namespace | Refused inside bubblewrap; a container follows the filter of its engine, and podman allows it | tested |
| Fill the disk, memory, or process table; run or print forever | Limits. The sum of all processes is limited only at level `strict` | tested |
| Type into the terminal of the owner | The command has its own session and no terminal | by construction |

## What is out of reach

Read this part before you rely on the rest.

- **A listed host is an exit.** The command can send there whatever it can read. The gate does not open encrypted traffic. A
  host that stores content for anyone, such as a code host or a file service, is an exit to anyone. List few hosts.
- **A credential that was granted can be used and copied.** Give an agent its own account, with the smallest rights and a spending limit.
- **A push is possible when a task gets both a Git host and a credential for it**, also one written in the address of a remote in
  `.git/config`. Keep both out of a builder; the factory pushes from outside.
- **The result is hostile data.** Code written inside runs with your rights if you run it outside. Build and test it inside too. Do not
  follow symbolic links when you collect results, and do not run Git with the settings of a nested repository that a command created.
- **The kernel is shared.** A flaw in the kernel, in bubblewrap or in the container engine breaks the wall. There is no system
  call filter besides the one of the container engine. For code that you believe is hostile, use a virtual machine.
- **Side channels.** Timing, load and free space of the disk are visible. So are the version of the kernel and the toolchain.
- **The level `plain` is not a wall.** It exists for machines without any other backend, and only for code that you would run yourself.
- **Membership in the `docker` group equals root on many systems.** Prefer rootless podman; the sandbox never shows either socket.
- **Two runs in one writable workspace** can attack each other, and can swap a path between the check and the start. One task, one workspace.
- **Wrong work.** The sandbox does not know whether a change is good. Gates, reviews and people decide that.

## Rules for the rest of the factory

1. Set `minimum` to `isolated` or higher for every project that runs an agent.
2. Keep the evidence file outside the paths that the command can write.
3. Grant paths, hosts and variables by name, from configuration, never from text that an agent wrote.
4. Treat a run with `stopped`, `refused_hosts` or `protected_created` as a fact for the gate, not as noise.

Found a way around? Report it as [SECURITY.md](../SECURITY.md) explains, not in a public issue.
