# Getting started

From a clone to one request that goes through the whole flow and reaches `main`, with a fake agent and a local Git repository; no
provider account is needed. Every Linux command below was run as written. **Requirements:** Linux or Windows 10/11, Python 3.11 or
newer, Git 2.41 or newer (Git for Windows on Windows). See [PLATFORMS.md](PLATFORMS.md) for what was proved on each.

## 1. Install

Linux:

```sh
git clone <repository-url> astronous-factory && cd astronous-factory
python3 -m venv .venv && . .venv/bin/activate
python3 -m pip install -e '.[dev]'
astronous --help
```

Windows (PowerShell):

```powershell
git clone <repository-url> astronous-factory; Set-Location astronous-factory
python -m venv .venv; .\.venv\Scripts\Activate.ps1
python -m pip install -e '.[dev]'
astronous --help
```

## 2. Create a home and check the configuration

All configuration and secrets live in `$ASTRONOUS_HOME` (PowerShell: `$env:ASTRONOUS_HOME`), never in a project repository. Use a
folder of its own for this tour:

Linux:

```sh
export DEMO="$PWD/tour" ASTRONOUS_HOME="$PWD/tour/home"
astronous init
sed -i 's/enabled: false/enabled: true/' "$ASTRONOUS_HOME/astronous.yaml"
astronous validate
```

Windows (PowerShell):

```powershell
$env:DEMO = "$PWD\tour"; $env:ASTRONOUS_HOME = "$PWD\tour\home"
astronous init
(Get-Content "$env:ASTRONOUS_HOME\astronous.yaml") -replace 'enabled: false', 'enabled: true' | Set-Content "$env:ASTRONOUS_HOME\astronous.yaml"
astronous validate
```

`init` writes `astronous.yaml` and two secrets with mode 0600, and replaces nothing. An account works only after a person writes
`enabled: true`, which the `sed` line does. `validate` lists every problem with its line; here it warns that `provider-a` has one
account, then says the file is valid. Every key is in [CONFIGURATION.md](CONFIGURATION.md).

## 3. See every decision, with no agent

```sh
astronous simulate my-project --requests 2
astronous simulate my-project --requests 1 --fail gate
```

`simulate` runs the real `decide` and configuration over pretend work: agents deliver, checks pass, people approve. A line is a time,
a subject, the rule that fired (`R6`, `B16`, ...; see [ARCHITECTURE.md](ARCHITECTURE.md)), the action and the facts behind it. In the
second run `R13` sends the request to `rework` and back. Nothing starts, and the times are assumed.

## 4. A repository and a fake agent

```sh
git init -q -b main "$DEMO/seed" && mkdir "$DEMO/seed/scripts"
printf '#!/usr/bin/env bash\necho checks pass\n' > "$DEMO/seed/scripts/check.sh"
git -C "$DEMO/seed" add -A && git -C "$DEMO/seed" -c user.name=demo -c user.email=demo@example.com commit -q -m initial
git clone -q --bare "$DEMO/seed" "$DEMO/repo.git"
```

The agent is any program that reads the prompt file it is given, works in its current directory, and writes a JSON verdict to
`$ASTRONOUS_OUTPUT`. A builder commits; a reviewer must name the commit it read (`reviewed_sha`).

```sh
cat > "$DEMO/fake-agent.py" <<'EOF'
import json, os, subprocess, sys
from pathlib import Path
prompt = Path(sys.argv[1]).read_text(encoding="utf-8")
if "READY|BLOCKED" in prompt:
    Path("hello.txt").write_text("hello from the fake agent\n", encoding="utf-8")
    identity = ["-c", "user.name=fake-agent", "-c", "user.email=agent@example.com"]
    subprocess.run(["git", "add", "hello.txt"], check=True)
    subprocess.run(["git", *identity, "commit", "-q", "-m", "feat: add hello.txt"], check=True)
    verdict = {"verdict": "READY", "summary": "added hello.txt",
               "criteria_met": [{"criterion": "hello.txt exists", "evidence": "hello.txt"}]}
else:
    tip = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    verdict = {"verdict": "APPROVE", "summary": "nothing to change", "reviewed_sha": tip}
Path(os.environ["ASTRONOUS_OUTPUT"]).write_text(json.dumps(verdict), encoding="utf-8")
EOF
sed -i -e "s|start: \[agent-cli.*|start: [python3, $DEMO/fake-agent.py, \"{input_file}\"]|" \
  -e "s|ssh://git.example/my-project.git|$DEMO/repo.git|" "$ASTRONOUS_HOME/astronous.yaml"
astronous validate
```

To check what a real agent returned: `python3 -m astronous.quality.roles validate --role code --input verdict.json`.

## 5. Run the factory

The coordinator keeps the state; the worker of `machine-a` runs the jobs. Start both in the background of this shell:

```sh
astronous start &
sleep 2
astronous worker machine-a &
sleep 20
```

The wait matters: a builder cannot start before the worker has reported the base commit of the repository. Without it the first try
fails and the engine retries after a minute.

```sh
astronous submit my-project "Add hello" --done-when "hello.txt exists" --area docs
astronous status
```

`--area` names the files the request may change; no other builder gets that area meanwhile. The request moves through `build`,
`gate`, `review`, `batch` and `approval` by itself. When `status` says `no place for gate ... limited by the last reading`, the machine
has less free CPU than the gate asks for, and the gate starts when load drops. Read the question that waits for a person:

```sh
astronous status --project my-project
astronous questions
```

`questions` prints a ready `astronous answer ... approve|reject --basis=...` line. Run it with `approve` and `--by owner`, a name from
`people` in the configuration. The basis is the commit shown; if the work changed since, the coordinator refuses the answer.

```sh
astronous status --project my-project
astronous why <request id>
git -C "$DEMO/repo.git" log --oneline main
```

After the merge `status` shows `main`, `why` lists each decision with its rule, facts and reason, and the log shows the merge commit
above `feat: add hello.txt`. Stop the background jobs with `kill $(jobs -p)`.

## Not available yet

- **Proof with 1,000 live agents:** [SCALE.md](SCALE.md) measured simulated ones.
- **macOS:** it is not tested. On Windows the whole factory runs, and [PLATFORMS.md](PLATFORMS.md) says what was not proved there.
