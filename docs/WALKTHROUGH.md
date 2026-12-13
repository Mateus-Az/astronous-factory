# Walkthrough

One request, from `submit` to `main`, in about five minutes and without an account of any provider: a short script plays the agent.
Every command and every output below comes from a real run. `tests/e2e/test_walkthrough.py` types this page again and fails when the
answers change.

You need Git, Python 3.11 and this package (`python3 -m pip install -e .`).

## 1. A project

Any Git repository works. This one is a web site with one check: every page has a heading.

```console
$ mkdir -p ~/demo/site && cd ~/demo/site && git init -q -b main
$ echo '<h1>Web shop</h1>' > home.html
$ echo 'for page in *.html; do grep -q "<h1>" "$page" || { echo "$page has no heading"; exit 1; }; done' > check.sh
$ git add . && git -c user.name=owner -c user.email=owner@example.com commit -qm 'chore: start the site'
$ git clone -q --bare ~/demo/site ~/demo/site.git
```

`site.git` is the shared repository. The factory fetches from it and pushes to it, and never looks at your own folder.

## 2. An agent

A real agent program reads a prompt, changes files, commits, and writes its answer to `$ASTRONOUS_OUTPUT`. So does this script. It also
plays the reviewer, which may only judge.

```console
$ cat > ~/demo/agent.sh <<'EOF'
prompt=$(cat)
if [[ $prompt == '# Role: builder'* ]]; then
  echo '<h1>Contact</h1>' > contact.html
  git add . && git -c user.name=agent -c user.email=agent@example.com commit -qm 'feat: add a contact page'
  echo '{"verdict": "READY", "summary": "Added contact.html",
    "criteria_met": [{"criterion": "the page exists", "evidence": "contact.html"}]}' > "$ASTRONOUS_OUTPUT"
else
  echo "{\"verdict\": \"APPROVE\", \"summary\": \"Small and correct\",
    \"reviewed_sha\": \"$(git rev-parse HEAD)\"}" > "$ASTRONOUS_OUTPUT"
fi
EOF
```

## 3. The factory

`init` creates the secrets and a first `astronous.yaml`. Replace that file with one that describes the project above:

```console
$ astronous init
created /your/home/.astronous/secrets/worker
created /your/home/.astronous/secrets/operator
created /your/home/.astronous/astronous.yaml
next: run `astronous add PROJECT_FOLDER`, then `astronous validate`
$ cat > ~/.astronous/astronous.yaml <<EOF
version: 1
people: {approve_batch: [owner], answer_request: [owner], enable_account: [owner], spend: [owner]}
adapters:
  demo: {start: [bash, $HOME/demo/agent.sh, "{model}", "{effort}"]}
providers:
  provider-a: {adapter: demo, models: [model-small, model-large], limits: {agents: 2}}
accounts:
  account-a: {provider: provider-a, enabled: true, home: ~/demo, machines: [machine-a], limits: {agents: 2}}
machines:
  machine-a: {capacity: {agent: 2, cpu: 2}, reference: true}
gates:
  check: {steps: {headings: [bash, check.sh]}}
  pages: {steps: {list: [bash, -c, "mkdir -p out && grep . *.html > out/pages.txt"]}, variants: [all], files: out/pages.txt}
projects:
  web-shop:
    repository: $HOME/demo/site.git
    gates: {gate: check, tests: check, evidence: pages}
EOF
$ astronous validate
warning: astronous.yaml:7: providers.provider-a: has 1 account; its work stops when that quota ends
/your/home/.astronous/astronous.yaml is valid: 1 projects, 1 providers, 1 accounts, 1 machines, 2 gates, 1 flows
```

The model policy picks a model and an effort for each job, so the command of the adapter names them (`{model}`, `{effort}`) and the provider lists
the models the policy may choose; this script ignores both. `validate` warns about whichever of them is missing.

Start the two processes. Use two terminals if you want to watch them.

```console
$ astronous start > ~/demo/coordinator.log 2>&1 &
$ until astronous status > ~/demo/status.txt 2>&1; do sleep 1; done
$ astronous worker machine-a > ~/demo/worker.log 2>&1 &
```

## 4. A request

```console
$ astronous submit web-shop 'Add a contact page' --done-when 'contact.html has a heading' --area contact.html --id r-contact
r-contact is in queue
```

`--area` names the files the request may change, so the factory can build requests with other areas at the same time.

Nobody has to do anything now. The factory starts the builder, runs the check, asks for a review, stacks the work on `main`, tests that
stack and collects the evidence. Then it stops, because only a person may go on:

```console
$ until astronous questions | grep -q approve_batch; do sleep 1; done
$ astronous status r-contact
r-contact  Add a contact page
stage    approval, for 0s
project  web-shop
reason   evidence.result is passed

kind         status    cause  machine    account    sandbox
start_agent  finished  ok     machine-a  account-a  none
run          finished  ok     machine-a  -          none
start_agent  finished  ok     machine-a  account-a  none
$ astronous questions
batch/b-1/ask_person:approve_batch/e4/5f64e1619556a02b469bb66338452bbcbdda48c6/a1  approve_batch for batch/b-1, asked 0s ago
    batch/b-1: 1 request(s): request/r-contact
    astronous answer batch/b-1/ask_person:approve_batch/e4/5f64e1619556a02b469bb66338452bbcbdda48c6/a1 approve|reject --basis=5f64e1619556a02b469bb66338452bbcbdda48c6
```

`main` has not moved:

```console
$ git -C ~/demo/site.git log --format=%s main
chore: start the site
```

## 5. Your approval

Copy the command that `questions` printed, choose `approve` and say who you are. `--basis` is the commit you approve: if the work changed in
the meantime, the answer is refused.

```console
$ astronous answer batch/b-1/ask_person:approve_batch/e4/5f64e1619556a02b469bb66338452bbcbdda48c6/a1 approve --basis=5f64e1619556a02b469bb66338452bbcbdda48c6 --by owner
batch/b-1/ask_person:approve_batch/e4/5f64e1619556a02b469bb66338452bbcbdda48c6/a1: approve, by owner
$ until astronous status r-contact | grep -q '^stage *main'; do sleep 1; done
$ git -C ~/demo/site.git log --format=%s main
Merge request/r-contact (batch 1)
feat: add a contact page
chore: start the site
$ git -C ~/demo/site.git show main:contact.html
<h1>Contact</h1>
```

## 6. Why it happened

Each decision was made by a rule and is recorded with its reason. `why` shows all of them; these are the moves:

```console
$ astronous why r-contact | grep -A1 'done'
2026-12-13 01:00:58  R7  move:gate [done]
    because delivery.status is delivered
--
2026-12-13 01:00:58  R15  move:review [done]
    because gate.result is passed
--
2026-12-13 01:00:59  R20  move:batch [done]
    because review.result is approve
--
2026-12-13 01:00:59  B4  batch/b-1  move:tests [done]
    because assembly.result is passed
--
2026-12-13 01:00:59  B7  batch/b-1  move:evidence [done]
    because tests.result is passed
--
2026-12-13 01:00:59  B10  batch/b-1  move:approval [done]
    because evidence.result is passed
--
2026-12-13 01:01:00  B16  batch/b-1  move:merge [done]
    because approval.answer is approve (owner answered approve); base.current is True
--
2026-12-13 01:01:00  R2  move:main [done]
    because git.merged is True (compared with 5f64e1619556a02b469bb66338452bbcbdda48c6)
--
2026-12-13 01:01:00  B2  batch/b-1  move:main [done]
    because git.merged is True (compared with 5f64e1619556a02b469bb66338452bbcbdda48c6)
```

The rules are in [`default.yaml`](../src/astronous/engine/flows/default.yaml), and you can change them: [engine](modules/engine.md).

## 7. The end

```console
$ kill %1 %2 && wait
$ cat ~/demo/worker.log
worker machine-a of http://127.0.0.1:7410; interrupt to stop
```

Interrupting loses nothing. Start both again and they go on where they stopped, with the agents that were at work.

## Next

- Your own agent program: `adapters` in [CONFIGURATION.md](CONFIGURATION.md), and [complete examples](../examples).
- What happens when a check is red, an agent crashes, a machine disappears, a quota ends or you refuse: each one is a scene that runs in
  [`tests/e2e`](../tests/e2e).
