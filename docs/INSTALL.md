# Install

Python 3.11 or newer, Git 2.25 or newer, and one agent program you already use. The only runtime dependency is PyYAML.

## From a checkout

```sh
python3 -m pip wheel . --no-deps --no-build-isolation --wheel-dir dist
python3 -m venv ~/.local/share/astronous/venv
~/.local/share/astronous/venv/bin/python -m pip install dist/astronous_factory-*.whl
mkdir -p ~/.local/bin && ln -sf ~/.local/share/astronous/venv/bin/astronous ~/.local/bin/astronous
```

`--no-build-isolation` uses the `setuptools` already installed, so the build needs no network; leave it out to let pip fetch
the build tools. Then, in the same terminal:

```sh
astronous --help
astronous doctor
astronous add PATH
```

`doctor` prints one fix per problem. `add PATH` reads your project and proposes the configuration: see
[onboarding](modules/onboarding.md). Everything lives in `$ASTRONOUS_HOME` (default `~/.astronous`).

A machine without network installs PyYAML from a folder of wheels: add `--no-index --find-links DIR` to the `pip install` line.

## Proof that the wheel works

`packaging/check_wheel.sh` builds the wheel, installs it in a new virtual environment away from the checkout, and from there runs
`astronous --help`, loads the nine packaged stack files, adds a sample project to a new configuration and checks it in a temporary copy.

```sh
PYTHON=/usr/bin/python3 WHEELHOUSE=DIR bash packaging/check_wheel.sh
```

It ends with `check_wheel: ok (astronous_factory-0.1.0-py3-none-any.whl)`. `PYTHON` is the interpreter that has `setuptools`;
`WHEELHOUSE` is optional.

## As a user service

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
| Wheel build, install in a clean virtual environment, `astronous --help`, packaged stack files, `add` and `check` from the installed copy | run, passes (`packaging/check_wheel.sh`) |
| Service files | accepted by `systemd-analyze --user verify`; not enabled on any machine |
| Container file | not built: it needs a base image from a registry, and no request to an outside service was allowed. Read it before the first use |
| `pip install` from an index | not run for the same reason; the wheel installs from a local folder of wheels |
