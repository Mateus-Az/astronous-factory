# notices

Package `astronous.observability.notices`. Tells a person what waits for an answer: **once per reason**, through the channel they
chose (command, signed webhook, desktop), with quiet hours, grouping, escalation when nobody answers, and no secret or code in the
message. It is given the list of what waits and decides nothing with a language model.

## In the running factory

`astronous start` tells people as soon as `$ASTRONOUS_HOME/config/notices.yaml` names one under `people`; without it nobody is told
and `astronous questions` is the place to look. Every 30 seconds the coordinator hands over every open question, and the alerts of the
last hour. A question goes to the first name under `people.approve_batch` or `people.answer_request` in `astronous.yaml`, so use the
same names in both files, or set `default_person`. A mistake in the file stops the start. The file is read once: restart after a change.
Nothing waits for a channel, and an answer ends the notice. Try a channel with `astronous notices test ana`.

## Five minutes

Work in an empty folder. `--now` replays a moment (seconds since the epoch); without it the clock is used. The first file says who
gets told where. The command channel is any program: it reads the message as JSON on standard input.

```sh
export ASTRONOUS_HOME=$PWD/home
mkdir -p "$ASTRONOUS_HOME/config"
cat > "$ASTRONOUS_HOME/config/notices.yaml" <<'YAML'
group_window_s: 0
channels:
  inbox:
    type: command
    argv: [python, -c, "import sys; open('inbox.txt', 'a').write(sys.stdin.read() + '\\n')"]
people:
  ana:
    channels: [inbox]
    quiet: {start: "22:00", end: "07:00"}
    escalate_to: bo
    escalate_after_s: 7200
  bo:
    channels: [inbox]
YAML
cat > waiting.json <<'JSON'
[{"reason": "approval:r-12", "person": "ana", "project": "web-shop",
  "summary": "Approve the merge; token=abc123 was in the log", "since": 36000},
 {"reason": "question:q-3", "person": "ana", "project": "web-shop",
  "summary": "Which database should the cart use?", "since": 40000}]
JSON
python -m astronous.observability.notices --now 43200 run --dry-run waiting.json
```

```text
"approval:r-12"
"question:q-3"
```

Both matters go in one message, and the secret is gone. Run it for real, then again: a reason is told once.

```sh
python -m astronous.observability.notices --now 43200 run waiting.json
python -m astronous.observability.notices --now 43300 run waiting.json
cat inbox.txt
```

```text
"approval:r-12"
"sent": []
2 things wait for you
token=[hidden]
```

Two hours later nobody has answered, so the next person is told, and the message says who was told first.

```sh
python -m astronous.observability.notices --now 50400 run waiting.json
cat inbox.txt
```

```text
"approval:r-12"
"person": "bo"
[first told ana]
```

Quiet hours hold what is not urgent until they end. A new matter at 23:00 waits for 07:00 the next day.

```sh
cat > late.json <<'JSON'
[{"reason": "question:q-9", "person": "ana", "project": "web-shop", "summary": "Pick a name for the release", "since": 82000}]
JSON
python -m astronous.observability.notices --now 82800 run late.json
python -m astronous.observability.notices --now 111600 run late.json
```

```text
"waiting": [
"question:q-9"
"sent": [
"question:q-9"
```

## The list of what waits

`run FILE|-` reads a JSON list (or `{"matters": [...]}`). The owner of the flow builds it from the questions and approvals it
holds; notices keeps no copy of the truth.

| Field | Meaning |
|---|---|
| `reason` | stable id of the matter, for example `approval:r-12`; the same reason is told once |
| `person` | who must answer; a name that is not in `people` goes to `default_person`, or is listed in `unrouted` |
| `project`, `summary` | what the person reads, after cleaning (below) |
| `urgent` | passes quiet hours and the grouping window, and goes first |
| `since` | when it began to wait, seconds since the epoch |

## How it decides

1. A reason new to the ledger is a candidate for its person. One already told is a candidate for **escalation** when its person has
   `escalate_to` and `escalate_after_s` passed since the last notice, up to `max_level` times (a loop in `escalate_to` ends there).
2. Candidates are grouped per person into one message. Urgent first, then oldest. More than `max_items` become "and N more", and
   the rest go in the next message.
3. A message waits until the oldest candidate has waited `group_window_s`, unless one is urgent or `max_items` is reached.
4. During a person's quiet hours only urgent candidates go; the others are `waiting`.
5. The channels of the person are tried in order until one accepts. If all fail, the reason is tried again after `retry_s`, doubling
   up to `retry_max_s`.
6. A reason that is no longer in the list is forgotten after `forget_after_s`; back before that, it is not told again. A reason
   handed to another person is a new matter.
7. The ledger is saved after each message, so a crash repeats at most the one message that was in flight.

The same matters and ledger give the same plan in any order.

## What a message may contain

Everything goes through one cleaner. It removes fenced and inline code, indented and shell lines, and lines that end like a
statement; and it replaces with `[hidden]` private keys, `password`, `token`, `api_key` and similar assignments, bearer and basic
credentials, passwords inside URLs and secret query parameters, well-known key formats and long opaque strings. Text is one line,
cut at `max_chars`. The secret of a webhook lives in an environment variable and is never in a message or a file.

## Channels

| Type | Keys | Behavior |
|---|---|---|
| `command` | `argv`, `timeout_s` | runs the program without a shell; `{title}`, `{body}`, `{person}`, `{urgency}` in an argument are replaced; the message as JSON is on standard input; non-zero exit or timeout is a failure |
| `desktop` | optional `argv` | `notify-send` with the same placeholders, and on Windows PowerShell, which reads the message from its input; a missing program is a failure, so the next channel is tried |
| `webhook` | `url`, `secret_env`, `timeout_s` | POST of the JSON; `https`, or `http` to this computer only; no redirects; headers `X-Astronous-Timestamp` and `X-Astronous-Signature: v1=<HMAC-SHA256 of "<timestamp>.<body>">` |

A receiver checks the request with `astronous.observability.notices.verify(secret, timestamp, body, signature, now)`, which also
refuses a timestamp more than five minutes old. A channel is anything with `name` and `send(message)`.

## Configuration

Layers, later wins: `defaults.yaml`, `$ASTRONOUS_HOME/config/notices.yaml`. Unknown keys are refused, and so is a person who names
a channel or an escalation target that does not exist.

| Key | Default | Meaning |
|---|---|---|
| `group_window_s` | 60 | how long a non-urgent message waits to collect more |
| `max_items`, `max_chars` | 10, 160 | lines per message, characters per line |
| `max_level` | 3 | escalations per reason |
| `max_deliveries` | 20 | messages per run |
| `max_reasons` | 5000 | matters accepted in one run |
| `retry_s`, `retry_max_s` | 60, 3600 | backoff after a failed delivery |
| `forget_after_s` | 86400 | how long a vanished reason is remembered |
| `timeout_s` | 15 | default timeout of a channel |
| `default_person` | empty | who gets matters for an unknown person |
| `channels`, `people` | empty | see above; a person has `channels`, `quiet: {start, end, utc_offset_minutes}`, `escalate_to`, `escalate_after_s` (7200) |

## Command line

`python -m astronous.observability.notices [--state-dir DIR] [--now SECONDS] run FILE|- [--dry-run] | test PERSON | status`. Output is
JSON. Exit 2: bad input or configuration. Exit 3: a delivery failed. `--dry-run` sends and saves nothing.

## Limits

- Delivery is at least once: a crash after a channel accepted a message and before the ledger was saved sends it again next run.
- Quiet hours are a daily window with a fixed offset; a change of daylight saving needs a new offset.
- Answers are not read back: a reason stops when the owner of the flow removes it from the list.
- Messages are plain text; a channel that needs another format wraps the JSON it receives.
