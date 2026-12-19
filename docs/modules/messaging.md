# messaging

Package `astronous.knowledge.messaging`. Changes the course of a running agent without a restart: messages sit in files and
the agent reads them at the next natural boundary (a commit, a build, before finishing).

## How it decides

- `read(name)` delivers each due, unexpired message **once** (a lock per reader) and lists the ids still awaiting
  confirmation. Oldest first, whatever the order of the files.
- A broadcast (`all`) keeps one receipt per reader: one reader's read or confirmation never hides it from another.
- State: `pending`, `delivered`, `confirmed`, `expired`. A delivered demand past its deadline without confirmation is `expired`.
- `blocking(name)` lists due, in-deadline demands not yet confirmed; a stop gate exits 1 on it.
- Limits on text, data, subject, generation and open messages per inbox. A higher priority may take the slot of the oldest
  unread lower one; otherwise a full inbox refuses, so a looping sender cannot flood an agent. A deadline or delivery time
  that is not a finite number is refused.
- Senders to one inbox take a lock for the check and the write: two senders of the same generation create one message and the
  inbox limit holds.
- `generation` makes automatic alerts idempotent; `replaces_same_subject` withdraws unread messages of the same subject.
- `escalate` tells one recipient, once per reader, about a demand that passed its deadline unconfirmed.
- Text from an untrusted sender is printed as quoted data, never as an order; every line of a text is indented and stripped
  of control characters, so it cannot imitate the header of another message. Names allow only `[A-Za-z0-9._-]`.
- A corrupt file goes to `quarantine/` with a warning. A failed write to the evidence trail never stops a message.

## In the running factory

The coordinator decides what is said, the worker puts it in the folder of the job, and the prompt names the command that reads it.
`coordinator/nearness.py` adds two lines, for builders only. Both compare names of files with the places where a request works: its
areas, the files its text names and those it already changed. No model and no Git is asked.

| When | Who hears it |
|---|---|
| Another request delivered a file there and is not on the base yet | Builders at work, as a message; later ones in the [context pack](context_pack.md), at most five requests |
| The base moved and changed a file there | Builders at work that started from an older base |

The same line is told once to a job. [collision](collision.md) is the stronger check: it merges what is already delivered, when it is declared.
There is no setting: a request whose areas, text and delivery name no place hears nothing.

## Configuration

Defaults are in `defaults.yaml`; override keys in `$ASTRONOUS_HOME/config/messaging.yaml` (unknown keys are refused).

```yaml
trusted_senders: [lead, scheduler]   # who may give orders
priorities:            # lowest to highest rank; the first is the default
  low:    {ttl_minutes: 60}
  normal: {ttl_minutes: 30}
  urgent: {ttl_minutes: 120, requires_confirmation: true}
```

## API and command line

`Messenger(MessageStore(root), load_settings(path), clock)`: `send(Draft)`, `read(name)`, `confirm(id, name, note)`,
`cancel(id, reason)`, `pending(PendingQuery)`, `blocking(name)`, `escalate(audience)`. Errors: `MessageError`.

```sh
python -m astronous.knowledge.messaging send --to web-shop-1 --from lead --text "Use the new API" --priority urgent
python -m astronous.knowledge.messaging read web-shop-1 --quiet        # empty output when nothing is new
python -m astronous.knowledge.messaging blocks web-shop-1               # exit 1 while a demand is open
```

Data lives in `$ASTRONOUS_HOME/messaging` (`--root` overrides); `--now EPOCH` fixes the clock.

## Limits

- In the running factory, what an agent edits outside its declared places is not known before it delivers. A delivery names at most 100 files
  and a moved base 1,000; a base that was rewritten names none.
- On Windows the folders of recipients and the files of messages have names written another way (`%a` for `A`), because there two names
  that differ only in case are one. Move a store between systems by sending its messages again.
- Cooperative: only an agent, or a script it calls, that runs `read` sees a message; a command already running is not interrupted.
- Nothing deletes old messages, so scans grow with history. Expiry is derived: the trail has no `expired` event.
- Readers of a broadcast are those that already read it plus the `audience` the caller passes.
- Text is not scanned for secrets; run the secrets gate before sending.
