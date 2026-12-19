# Install

Python 3.11 or newer, Git 2.25 or newer (Git for Windows on Windows), and one agent program you already use. The only runtime
dependency is PyYAML.

## On Windows: WSL 2

The factory runs on Windows itself: go to [From a checkout](#windows-powershell). This part is for a project that builds only on Linux.
Windows has a Linux of its own: WSL 2 runs a real Linux kernel, so the factory runs as it does on Linux. Windows 10 version 2004 or newer, or Windows 11, with virtualization on in the firmware.

1. **Install WSL 2 with Ubuntu.** In PowerShell as administrator:

   ```powershell
   wsl --install -d Ubuntu-24.04
   ```

   Restart the computer when it asks: the install turns on the two Windows features WSL needs. Then `wsl -l -v` must show
   `VERSION 2` for `Ubuntu-24.04`. If it shows `1`, run `wsl --set-version Ubuntu-24.04 2`. systemd needs WSL 0.67.9 or
   newer: `wsl --version` and `wsl --update`.

2. **Open Ubuntu** from the Start menu (or `wsl -d Ubuntu-24.04`) and create the Linux user it asks for. Every command
   below runs in that terminal, not in PowerShell.

3. **Install Python and Git.**

   ```sh
   sudo apt update && sudo apt install -y python3 python3-venv git
   python3 --version
   ```

   Ubuntu 24.04 has Python 3.12, newer than the 3.11 the factory needs.

4. **Install the factory inside the Linux home.** Clone with the Linux Git, not into a Windows folder:

   ```sh
   mkdir -p ~/src && cd ~/src
   git clone https://github.com/Mateus-Az/astronous-factory.git
   cd astronous-factory
   python3 -m venv .venv && . .venv/bin/activate
   python3 -m pip install -e .
   mkdir -p ~/.local/bin && ln -sf ~/src/astronous-factory/.venv/bin/astronous ~/.local/bin/astronous
   astronous --help
   ```

   The link puts `astronous` where the units of step 7 look for it, `~/.local/bin`. Ubuntu adds that folder to `PATH`
   at the next login when it exists, so a new terminal finds the command without activating `.venv`.

5. **Sign in to the agent program inside WSL.** Run it once in this terminal and log in: its account folder and its token
   stay in the Linux home, so a login made in PowerShell is invisible here. When it prints a link, open it in the Windows
   browser and paste the code back; the two sides share the network, not the home.

6. **Check the installation.**

   ```sh
   astronous init
   astronous doctor
   ```

   `doctor` prints `OK   wsl: WSL 2, kernel …`. It warns instead when the kernel is WSL 1 (`pidfd_open` is missing) and
   when the home or the folder you run it in is on the Windows disk. Make every other line `OK` before going on.

7. **Turn on systemd and use the units of `packaging/`.** WSL does not start systemd by itself. Write:

   ```ini
   # /etc/wsl.conf  (sudo nano /etc/wsl.conf)
   [boot]
   systemd=true
   ```

   Save, then in PowerShell run `wsl --shutdown`, and open Ubuntu again. `systemctl is-system-running` answers `running`.
   The units are the ones [As a user service](#as-a-user-service) describes, unchanged. The new terminal starts in the
   home, so go back to the checkout first:

   ```sh
   cd ~/src/astronous-factory
   mkdir -p ~/.config/systemd/user
   cp packaging/astronous.service 'packaging/astronous-worker@.service' ~/.config/systemd/user/
   systemctl --user daemon-reload
   systemctl --user enable --now astronous.service
   systemctl --user enable --now astronous-worker@machine-a
   loginctl enable-linger "$USER"
   ```

8. **Open the panel in the Windows browser.** Start the panel inside WSL and open the link it prints, in Edge or Chrome:

   ```sh
   ~/src/astronous-factory/.venv/bin/python -m astronous.interface.panel
   ```

   Ubuntu has `python3` but no `python`, and the factory is installed only in `.venv`, so call the Python of `.venv` by
   its path; `. ~/src/astronous-factory/.venv/bin/activate` first works as well. WSL forwards `127.0.0.1`, so the `http://127.0.0.1:7411/…` link works unchanged in the Windows browser. The
   [panel page](modules/panel.md) has the rest.

### What to avoid

- **A project or a home under `/mnt/`.** `/mnt/c` is the Windows disk seen through a translation layer: every read is
  slower, and file modes are invented, so Git reports changes nobody made and a script is not executable. Clone and work
  under the Linux home (`~/src`). `astronous doctor` warns with `wsl-path` when it finds one.
- **WSL 1.** Its kernel is 4.4 and has no `pidfd_open`, which the factory uses to follow and end an agent's process.
  `astronous doctor` warns with `wsl`. Convert the distribution with `wsl --set-version` after a backup.
- **A login made on the Windows side.** The agent's token stays in the Windows profile; WSL does not see it.

### The limit

A project that only builds with Windows tools — MSVC, the .NET Framework, a Windows-only SDK or engine — does not build
inside WSL. Run the factory on Windows itself for it: [From a checkout](#windows-powershell).

## From a checkout

### Linux

```sh
python3 -m pip wheel . --no-deps --no-build-isolation --wheel-dir dist
python3 -m venv ~/.local/share/astronous/venv
~/.local/share/astronous/venv/bin/python -m pip install dist/astronous_factory-*.whl
mkdir -p ~/.local/bin && ln -sf ~/.local/share/astronous/venv/bin/astronous ~/.local/bin/astronous
```

### Windows (PowerShell)

```powershell
python -m venv "$env:LOCALAPPDATA\astronous\venv"
& "$env:LOCALAPPDATA\astronous\venv\Scripts\python.exe" -m pip install .
$env:Path = "$env:LOCALAPPDATA\astronous\venv\Scripts;$env:Path"
```

To keep `astronous` on `PATH` in new terminals, add `%LOCALAPPDATA%\astronous\venv\Scripts` to your user `Path` environment variable.

`--no-build-isolation` uses the `setuptools` already installed, so the build needs no network; leave it out to let pip fetch
the build tools. Then, in the same terminal (Linux or Windows):

```sh
astronous --help
astronous init
astronous doctor
astronous add PATH
astronous check PATH --allow-run
```

`init` creates `astronous.yaml` and its two secrets without replacing existing files. `doctor` prints one fix per problem (and
detects agent programs installed as `.cmd` shims by `npm` on Windows). `add PATH` reads your project and proposes the configuration:
see [onboarding](modules/onboarding.md). Everything lives in `$ASTRONOUS_HOME` (PowerShell: `$env:ASTRONOUS_HOME`; default
`~/.astronous`, or `%USERPROFILE%\.astronous` on Windows).

A machine without network installs PyYAML from a folder of wheels: add `--no-index --find-links DIR` to the `pip install` line.

After checking `astronous.yaml` and setting `enabled: true` on an account:

```sh
astronous validate
astronous start            # terminal 1: the coordinator
astronous worker machine-a # terminal 2: the worker
```

## Proof that the wheel works

`packaging/check_wheel.sh` builds the wheel, installs it in a new virtual environment away from the checkout, and from there runs
`astronous --help`, loads the nine packaged stack files, adds a sample project to a new configuration and checks it in a temporary copy.

```sh
PYTHON=/usr/bin/python3 WHEELHOUSE=DIR bash packaging/check_wheel.sh
```

It ends with `check_wheel: ok (astronous_factory-0.1.0-py3-none-any.whl)`. `PYTHON` is the interpreter that has `setuptools`;
`WHEELHOUSE` is optional.

## As a user service

### Linux (systemd)

`packaging/astronous.service` runs `astronous start`; `packaging/astronous-worker@.service` runs `astronous worker NAME` for the machine
`NAME`. Both expect the command in `~/.local/bin` and the data in `~/.astronous`; both were accepted by
`systemd-analyze --user verify`.

```sh
mkdir -p ~/.config/systemd/user
cp packaging/astronous.service 'packaging/astronous-worker@.service' ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now astronous.service
systemctl --user enable --now astronous-worker@machine-a
loginctl enable-linger "$USER"
```

The last line keeps the services running when you are logged out.

### Windows (Task Scheduler)

`packaging/astronous-tasks.ps1` registers per-user Task Scheduler tasks for the coordinator and a worker without administrator
rights. They start at sign-in, restart on failure, run without a visible console window, and write logs under
`%USERPROFILE%\.astronous\logs\` (or `$env:ASTRONOUS_HOME\logs\`).

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File packaging\astronous-tasks.ps1 register -Machine machine-a -StartNow
powershell -NoProfile -ExecutionPolicy Bypass -File packaging\astronous-tasks.ps1 status -Machine machine-a
powershell -NoProfile -ExecutionPolicy Bypass -File packaging\astronous-tasks.ps1 remove -Machine machine-a
```

## In a container

`packaging/Containerfile` builds a wheel, installs it in a slim Python image and runs as an unprivileged user with the data in the
`/data` volume. Bind the port to `127.0.0.1` unless `factory.expose` is set in the configuration.

```sh
podman build -f packaging/Containerfile -t astronous-factory .
podman run --rm -v astronous-data:/data astronous-factory init
podman run -d -v astronous-data:/data -p 127.0.0.1:7410:7410 astronous-factory
```

## What was run, and what was not

| Part | State |
|---|---|
| Wheel build, install in a clean virtual environment, `astronous --help`, packaged stack files, `add` and `check` from the installed copy | run on Linux, passes (`packaging/check_wheel.sh`) |
| Native Windows PowerShell commands (`astronous --help`, `init`, `add`, `check`, `doctor`, `validate`, `packaging\astronous-tasks.ps1`) | run on Windows CI (`tests/unit/test_onboarding_guide.py`, `tests/unit/test_windows_tasks.py`) |
| The whole factory on Windows, from a checkout and from an installed wheel | run on Windows CI; [Platforms](PLATFORMS.md#windows) lists what was proved and what was not |
| Service files | accepted by `systemd-analyze --user verify`; not enabled on any machine |
| Container file | not built: it needs a base image from a registry, and no request to an outside service was allowed. Read it before the first use |
| `pip install` from an index | not run for the same reason; the wheel installs from a local folder of wheels |
| Windows through WSL 2 | the guide was written from the documentation, not run on a Windows machine here. `.github/workflows/wsl.yml` attempts it on the Windows runner of GitHub (including the `wsl-path` warning from a checkout under `/mnt/`); it had not run when this page was written |
