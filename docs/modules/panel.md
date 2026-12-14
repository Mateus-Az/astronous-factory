# panel

A local web page for the people of the factory: what waits for them, what is stuck and why, every decision about a
request, capacity, quality and cost. It reads and answers through the coordinator; it decides nothing.

## Use it in five minutes

1. Have the factory running (`astronous start`). The panel reads its address and the operator secret from
   `$ASTRONOUS_HOME/astronous.yaml`.
2. Say who answers. The name must be in `people` of `astronous.yaml`. Skip this if it is your system user.

   ```yaml
   # $ASTRONOUS_HOME/config/panel.yaml
   person: owner
   ```

3. Start the panel. It prints a link that works once, for five minutes.

   ```sh
   python -m astronous.interface.panel
   ```

4. Open the link. The browser stays logged in for 12 hours, also when the panel restarts.
5. For another browser, or when the link is too old, ask for a new one while the panel runs:

   ```sh
   python -m astronous.interface.panel link
   ```

On the first screen, look at the evidence, press `Approve`, and press it again: the button then names the commit. If the
work changed meanwhile, nothing is recorded, the page says so, and the new question appears with its own commit.

Keys: `1` to `5` open a screen, `/` searches, `j` and `k` move, `Enter` opens, `Esc` closes, `?` lists them.

## Screens

| Screen | Shows |
|---|---|
| Now | Questions first; then requests longer than `stuck_after` in one stage with the last decision; what cannot take work; what moves |
| Requests | Search and filters over all requests; path, decisions with rule, facts and reason, jobs, evidence |
| Capacity | Machines, accounts with used share and forecast, every limit, fullest first |
| Quality | Passed and returned checks in the recent decisions; reviewers, mutation and evaluation when reported |
| Cost | Cost per project, account and model when reported, or else tokens per provider, account, model and role, rounds per request and the share without a delivery; agents started |

Reviewers, mutation, evaluation, cost and the quota forecast come from optional `GET /v1/reports/<name>` routes. A
coordinator without them answers 404 and the page says that it does not report them; it never shows zero instead.

## Configuration

`$ASTRONOUS_HOME/config/panel.yaml` replaces keys of `defaults.yaml` next to the code.

| Key | Default | Meaning |
|---|---|---|
| `listen` | `127.0.0.1:7411` | Address. Outside this computer it also needs `expose: true` |
| `hosts` | `[]` | Other names in the address bar, for example behind a TLS proxy; the first one is used in links |
| `person` | system user | Who answers. The page cannot choose it |
| `stuck_after` | `2h` | Time in one stage after which a request is listed as stuck |
| `session` | `12h` | How long a login lasts |
| `path`, `final_stages`, `waits_for_person` | the standard flow | Change them when a project uses other stages |

## How it works

- `mirror` follows the coordinator with one thread and keeps its answers in memory. Ten open pages cost the coordinator
  the same as one. A decision names the request to read again; totals that differ, more than 50 changes at once or a lost
  connection cause a full read.
- `index`, `activity` and `attention` are pure: same answers, same screen, in any order.
- The browser waits on `/api/live`. When the panel or the coordinator restarts, the page keeps the last picture, says
  that it is not live, and continues by itself.
- The list draws only the rows in sight.

## Safety

- The operator secret stays in the server process. The link carries a one time token after `#`, which browsers do not send.
- A session has two halves: a cookie that scripts cannot read and a key that stays with this address. Both are needed, and
  only their digests are stored (`$ASTRONOUS_HOME/panel/sessions.json`, mode 0600).
- Another `Host`, another `Origin`, or a change that is not JSON from the page itself is refused.
- The content policy allows only the page's own files and no markup from scripts. Text from agents becomes text nodes.
  Evidence is typed by its first bytes, never by the name an agent gave it.

## API

`Panel(settings, coordinator, home)` in a `with` block runs it; `issue_link()` returns a login link. `coordinator` is any
object with `get`, `post` and `read_evidence` (see `coordinator.Coordinator`).

## Limits

- Everybody who logs in answers as the one configured `person`. Run one panel per person, with another `ASTRONOUS_HOME`.
- It speaks plain HTTP. Outside this computer, put a proxy with TLS in front.
- Programs of the same system user can read the operator secret anyway; the panel does not protect from them.
- Checks and started agents are counted in up to 5,000 recent decisions, not in the whole history.
