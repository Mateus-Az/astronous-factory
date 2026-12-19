# host

Package `astronous.delivery.host`. Issues in, pull requests out: GitHub through its REST API, or a plain Git repository with no host
at all. It reports what happened and shows what was done; it never decides what to do with either.

## In the running factory

`astronous start` connects every project that is both in `astronous.yaml` and in `$ASTRONOUS_HOME/config/host.yaml`, under the same name.
Without that file nothing is connected, and with `send: false`, the default, issues come in and nothing is written. The file is read at
the start, and a mistake in it stops the start.

| On the host | In the factory |
|---|---|
| A labelled issue | A request. Its section `## Done when` is the proof of done; without one, a fixed sentence asks for a test |
| The issue is closed or loses the label | The request is cancelled |
| A listed person approves the pull request, or asks for changes | The answer to the question about that commit, if `people.approve_batch` has the name |
| An edit, a comment, a label set again, a pull request closed by hand | Nothing but a warning in the log. Open a new issue, or use `astronous` |

| In the factory | On the host |
|---|---|
| A request from an issue moves | The comment on its issue says where it is |
| A question asks about a commit, such as the approval of a batch | A pull request `batch-<id>` with exactly that commit, its members and its evidence |
| The worker advanced the target branch | The status of the commit passes; GitHub closes the pull request by itself |

So what a person approves on the host is what is merged, bit by bit. The commit is fetched from `remote` when `clone` does not have it.
Do not leave `astronous host watch` running for a connected project: both would write to the same pull requests.

## In five minutes

This runs as it is, in an empty folder, with a Git repository on your own disk. First a project, with one finished change to deliver:

```sh
export ASTRONOUS_HOME="$PWD/factory"
git init --quiet --bare --initial-branch=main shop.git
git init --quiet --initial-branch=main shop
git -C shop config user.name "Builder"
git -C shop config user.email "builder@example.com"
git -C shop commit --quiet --allow-empty --message "start"
git -C shop push --quiet ../shop.git main
git -C shop switch --quiet --create work
git -C shop commit --quiet --allow-empty --message "add a cart"
```

Say where it lives. `send` is false until you turn it on, so this only shows what would be written:

```sh
mkdir -p factory/config
cat > factory/config/host.yaml <<END
projects:
  web-shop:
    host: git
    remote: ../shop.git       # a path here starts at the clone
    clone: ../../shop         # and one here at the folder of this file
    send: false
END
commit=$(git -C shop rev-parse HEAD)
python3 -m astronous.delivery.host deliver web-shop r-1 --title "Add a cart" --summary "Adds the cart" --commit "$commit" --result passed
python3 -m astronous.delivery.host plan web-shop
```

Turn it on, send, read what people see, then merge and watch it being noticed:

```sh
sed -i.bak 's/send: false/send: true/' factory/config/host.yaml
python3 -m astronous.delivery.host sync web-shop
git -C shop.git show refs/astronous/r-1/proposal
git -C shop push --quiet ../shop.git work:main
python3 -m astronous.delivery.host sync web-shop
python3 -m astronous.delivery.host events web-shop
```

**With GitHub**, change the entry. Create a fine-grained token for that one repository with write access to contents, issues, pull
requests and commit statuses, and put it in a file only you can read (`chmod 600`; on Windows the access list
counts, and the message that refuses a file has the `icacls` command to run):

```yaml
projects:
  web-shop:
    host: github
    repository: example/web-shop
    clone: ~/Work/web-shop                 # a clone that has the commits to deliver
    token: {file: ../secrets/github}       # relative to this file; or {environment: CODE_TOKEN}
    people: {some-login: owner}            # who may approve on GitHub, and their name in the factory
    send: false
```

Run `sync` to see the open issues labelled `astronous` arrive, `plan` to see what would be written, then set `send: true` and leave
`watch` running.

## What comes in

| On the host | Event |
|---|---|
| An open issue has the label | `requested`, with request id `<project>-issue-<number>` |
| Its title or text changes | `edited` |
| It is closed, or loses the label | `withdrawn`, with the reason |
| It is opened or labelled again | `restored` |
| A person comments on the issue or pull request, in a review or on a line | `commented` |
| A listed person approves or asks for changes | `approved`, `rejected`, with the full commit |
| The pull request is merged, or closed without merge | `merged`, `abandoned` |

**Text is data.** `title`, `text` and `author` are marked untrusted, lose control characters, and are never searched for orders. Only
`/approve COMMIT` and `/reject COMMIT why` at the start of a comment mean something, and only when the login is in `people`, the comment
was never edited (others can edit it), and the commit (7 characters or more) is the one delivered. A review needs no command: GitHub
binds it to a commit. Anything else stays a comment, with the reason it was not a decision. `people` gives a name, not a right: the
factory still checks `people.approve_batch`.

**Who can ask.** On most repositories only maintainers can set a label, but an issue template can set it for anybody. List
`requesters` to accept issues only from those logins. The author can edit the text after you label it: that arrives as `edited`.

## What goes out

A delivery says what the host should show about one request. The module compares it with what was sent and writes only the difference:

1. **Branch** `astronous-pr/<request>`. Commits the factory did not send are never overwritten; the delivery waits and says why.
2. **Draft pull request** with the summary and a table of evidence. It updates only its own block, so your notes around it stay. GitHub's
   REST API cannot end a draft: press "Ready for review", or set `draft: false`.
3. **Commit status** `astronous`: pending, success or failure.
4. **One comment**, on the issue or else on the pull request, updated in place.

Text of agents passes `secrets_gate` first, and cannot mention people, close issues or hide itself in HTML comments. After a person
closes the pull request, only the comment is still updated.

## Crash, limits, waiting

- Each object carries a key: branch name, marker in the text, or status context. Before creating, the module looks for it, so a crash
  between a write and its record creates nothing twice. Events are stored before the position in the host moves, and have stable keys.
- One lock per project: two processes take turns, and the second finds nothing left to send.
- An idle cycle costs two conditional requests, whatever the number of requests; GitHub does not count an unchanged answer.
- `Retry-After` and the rate limit reset are obeyed, also after a restart. Other failures wait 1, 2, 4... up to 60 minutes. A delivery
  that the host refuses waits alone.
- At most `writes_per_cycle` writes; the rest follows in the next cycle.
- The token is read from where the configuration says, never shown, never sent after a redirect or to another address. Git receives it
  in its environment, only for `https` on the same host.

## Configuration

`$ASTRONOUS_HOME/config/host.yaml`, one entry per project. Unknown keys are refused and all problems are listed together.

| Key | Default | Meaning |
|---|---|---|
| `host`* | | `github` or `git` |
| `clone`* | | Local repository that has the commits; relative to this file |
| `repository` | | `owner/name`; required for `github` |
| `remote` | GitHub, by `https` | Address Git pushes to; required for `git` |
| `base` | `main` | Branch the work goes into |
| `send` | `false` | Nothing is written to the host while it is false |
| `token` | | `{file: PATH}` (mode 0600) or `{environment: NAME}`; required for `github` |
| `people` | `{}` | Login to person: who can approve or reject through the host |
| `requesters` | `[]` | Logins whose issues are taken; empty accepts any labelled issue |
| `label` | `astronous` | Label that makes an issue a request |
| `draft` | `true` | Open pull requests as drafts |
| `branch_prefix` | `astronous-pr/` | Must end with `/` |
| `login` | asked from the host | Account of the token; needed for an app token, which cannot ask |
| `api` | `https://api.github.com` | For GitHub Enterprise: `https://HOST/api/v3` |
| `poll` | `60s` | Pause between cycles of `watch` |
| `writes_per_cycle` | `40` | Writes in one cycle |
| `webhook` | off | `{listen: 127.0.0.1:7420, secret: {file: PATH}}` |

**Webhook (optional).** It only makes `watch` read at once. The signature is checked and the content is thrown away, so a lost, repeated
or forged call cannot create an event. It listens on this computer only; put a tunnel or a proxy in front.

## Commands and API

`python3 -m astronous.delivery.host [--config FILE] COMMAND PROJECT`: `plan`, `sync`, `watch`, `events` (each with `--json`) and
`deliver PROJECT REQUEST [--title --summary --note --commit --result] [--file delivery.json]`. Exit code 1 means a problem was reported.
A file also takes `evidence: [{name, result, detail, url}]`. Data lives in `$ASTRONOUS_HOME/host/<project>/`.

```python
connector = build_connector(load_settings(path, "web-shop"), factory, data_folder, os.environ, time.time)
connector.plan()     # Report: every missing write; calls nobody
connector.cycle()    # Report: events, steps, problems, more, retry_at
```

`factory` is a port with two methods: `accept(event) -> bool`, which must ignore a repeated `key`, and `deliveries()`. `FolderFactory`
keeps both in files. Another code host is a new class with the five methods of `CodeHost`.

## Limits

- An issue is not closed when its request reaches the target branch; its comment says so.
- Tested against a local imitation of GitHub, not against the real service.
- Plain Git has no issues or identities: requests and approvals come from the factory. A squash merge is not recognized there.
- An approval that is dismissed on GitHub after it was read stays approved in the factory, for that commit only.
- Deleted and transferred issues leave no trace in GitHub's list, so they are not withdrawn.
- More than 500 objects changed within one second stop the reading with an error. Up to 2,000 comments are read per issue.
- `FolderFactory` keeps every event; remove old files yourself only after the position in `state.json` has passed them.
