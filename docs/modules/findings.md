# findings

Nobody works on a review finding until code has seen its proof. This module refuses findings without proof, joins
duplicates, runs or reads each proof again, and returns one verdict. Only confirmed findings go back to the builder.

## Try it in five minutes

A shop whose last commit forgets the shipping cost, and a reviewer that noticed:

```sh
git init -q -b main shop && cd shop
git config user.name Demo && git config user.email demo@example.com
printf 'def total(price, shipping):\n    return price + shipping\n' > cart.py
printf 'from cart import total\nassert total(2, 3) == 5\n' > check.py
git add . && git commit -qm "cart" && git switch -qc work
printf 'def total(price, shipping):\n    return price\n' > cart.py
git commit -qam "simplify the cart"

# 1. Which reviewers does this change need?
python3 -m astronous.quality.findings reviewers --base main

# 2. The reviewer answers in the verdict format of the roles module.
cat > ../review.json <<END
{"verdict": "CHANGES", "summary": "The total is wrong.", "reviewed_sha": "$(git rev-parse HEAD)",
 "findings": [{"severity": "high", "reach": "default", "axis": "test", "file": "cart.py", "line": 2,
  "problem": "the total ignores the shipping cost", "fix": "add shipping",
  "anchor_kind": "reproduction", "anchor": "python3 check.py"}]}
END

# 3. Check the proof and decide. Exit status: 0 APPROVE, 1 CHANGES, 3 DOUBT, 2 unusable input.
python3 -m astronous.quality.findings settle --request R1 --base main --review code:provider-a=../review.json

# 4. How often is each reviewer right?
python3 -m astronous.quality.findings scores
```

`settle` ran `python3 check.py` on a copy of the commit and on a copy of the base. It failed only on the commit, so
the finding is `confirmed` and the verdict is `CHANGES`. Your checkout was not touched.

## What counts as proof

| `anchor_kind` | `anchor` | How it is confirmed |
|---|---|---|
| `reproduction` | One command, no shell syntax, that fails while the problem exists | Run on the commit, then on the base |
| `criterion` | A line of the request | Found in the `--requirement` text; the file and line exist |
| `rule` | `AGENTS.md: text of the rule` | Found in that file, on the base or the commit; the file and line exist |

A `criterion` or `rule` quote shows that the rule is real, not that it is broken. With an adviser configured, a second
agent confirms each blocking one; without, code reading is all there is.

## What happens to a finding

| Status | Meaning | Returns to the builder |
|---|---|---|
| `confirmed` | The proof holds | yes |
| `person` | It blocked on `person_after` commits (default 3) | no, a person decides |
| `inconclusive` | The command could not run or ran out of time, or the second agent is in doubt | no |
| `preexisting` | The base has the same problem | no |
| `repeated` | Answered in an earlier round, and the evidence is the same | no |
| `rejected` | The command passes, the quote is not there, or the second agent says no | no |
| `refused` | No proof, or the guard forbids the command | no |

- **Old problems.** A command counts as old when it fails with the same output on the base; a rule, when the line is
  more than `near_lines` from the change. It still blocks if the request promised it (`axis` or `anchor_kind`
  `criterion`, or `false_delivery`), or if `reached_from: "path:line"` names a changed line that now leads to it.
- **Duplicates.** Same command, or same file within `near_lines` with the same quote or similar words. One valid proof
  is enough for the group; each reviewer is still measured by its own proof.
- **Closing one.** `answer --request R1 --finding <id> --by <who> --reason <text>`. It returns only if the failure, the
  command or the flagged line changes.

Verdict, first that applies: a `person` item gives `DOUBT`; a blocking confirmed one gives `CHANGES`; a blocking
inconclusive one, a reviewer in doubt or a second opinion that failed gives `DOUBT`; else `APPROVE`. Votes do not count.

## Second opinion

Asked when the risk is high, a file is in a sensitive area, or the change is large. Configure a program per provider;
it reads one JSON question on standard input and prints the answer:

```yaml
# $ASTRONOUS_HOME/config/findings.yaml
advisers:
  provider-b: [my-agent, --json]
second_opinion: {risks: [high], areas: ['*/auth/*'], changed_lines: 500}
reviewers:
  image: {files: ['*.css'], except: [], risks: []}
```

`plan --request R1 --plan plan.md --risk high --area src/auth/ --author provider-a` asks the same about a plan before
the build. Disagreement between providers is stored in `disagreements` with the verdict the evidence gave. With no
other provider configured the opinion is recorded as `not asked` and the round continues. All keys: `defaults.yaml`.

## In the running factory

`settle_reviews: true` in the same file, on the machine of the worker and read when it starts, makes every review pass through here
before its verdict counts. Only confirmed findings return to the builder; `DOUBT` goes to a person with its reasons. It is off by
default: a reviewer that does not quote word for word would lose real findings, so look at `scores` first. Each role is settled alone
and each machine keeps its own ledger.

## API

```python
plan = plan_reviews(settings, roles, risk, files, changed_lines)  # needed and skipped, each with a reason
outcome = settle_round(case, ledger, settings, tools)             # a dictionary; `for_builder` is what goes back
opinion = review_plan(plan_case, ledger, settings, adviser)       # None when the rule does not ask
```

`Tools` holds the ports: `Tree` (read a file, run a command), `Adviser` (ask another provider) and a monotonic clock.
Rounds are in `$ASTRONOUS_HOME/findings/findings.db` for `keep_days`. The same facts return the stored round, unless
something was left unsettled. Give all reviews of a commit in one call: a later call for it replaces the round.

## Limits

- Commands run with the user's rights under the guard's rules, behind the `wrap` of the machine if there is one. Commands of one round share a copy, so one that changes files can affect the next.
- The copies hold only committed files. A command that needs installed dependencies needs a prepared `Tree`.
- A failing command is taken at its word: code cannot tell whether it fails for the reason the reviewer gives. Output
  that differs on every run (a random order, a process number) makes an old problem look new, which blocks.
- On Windows a command also receives the variables that system needs (`SYSTEMROOT`, `TEMP`, `PATHEXT` and alike), `HOME` in
  `environment` brings `USERPROFILE`, and a backslash in a command belongs to a path.
- A flaky command can be confirmed once and rejected later; it runs one time per round.
