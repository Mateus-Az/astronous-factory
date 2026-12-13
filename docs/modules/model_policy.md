# model_policy

Picks provider, account, model and effort for one task from measured results, with the owner's fixed rules on top. Package
`astronous.routing.model_policy`. No language model is involved: the same facts give the same decision.

## How it decides

Each step may only refine the one before it. Rules are never overridden by data.

1. **Owner rules.** `required` rules force a provider, model or effort; `forbidden` rules veto models whose name contains a listed
   term (`unless_requested` lets an owner request lift it). Contradicting rules are refused. See *Several providers* below.
2. **History.** A setting (provider, model, effort) qualifies with at least `min_samples` records of the same kind and role and a
   first-try rate of at least `quality_floor` (`strict_quality_floor` at the last risk level). Every started task counts, failures
   included. The lowest median tokens wins (minutes if any lacks tokens), then minutes, rate, priority.
3. **Default matrix.** Without a qualified setting, `defaults[role][risk]` applies, forced fields written over it.
4. **Exploration.** One task in `exploration_every`, chosen by a hash of its id, runs one effort step lower, so history can learn
   whether less is enough. Never at the strict risk, on a retry, or when an effort is forced.
5. **Retry.** Every `escalate_after` failed attempts (1) climb one step: the effort on `ladders.effort`, and from its top the model on
   `ladders.model`. Forced fields stay and a forbidden model is never reached.
6. **Diff size.** A review with a known diff moves to the top model when it is large or critical, to the bottom one when it is
   small and the risk is not strict.
7. **Accounts.** Several accounts work at the same time; none is drained before the next.
   - *Sticky.* A task that names its `account` returns to it while it is available; prompt caches belong to one account. When
     that account's provider has a qualified measured setting, the task stays on that provider even if another is cheaper.
   - *Spread.* Otherwise the available account with the lowest projected use wins:
     `used + running * expected_use_per_task`, so tasks opened between two readings do not all land on one account.
   - *Warm prefix.* Among accounts within `affinity_tolerance_pct` of the best, one that ran the same project and role
     within `cache_ttl_minutes` is preferred.
   - *Same facts, same choice.* Ties go to the account name, whatever the order of the input.
   - If the provider has no available account, a measured alternative is used unless an owner rule blocks the switch;
     otherwise the decision is `wait`.

   Using several accounts must respect each provider's terms. Only a person enables an account; this module never does.

## Several providers

A `defaults` cell or the `force` of a `required` rule may say `providers: [a, b]` instead of `provider: a`. The same model and effort
go to the first one that can take the work, tried in that order; a task keeps the provider of its own account while that account is open.

```yaml
required:
  - {id: hard-work, when: {risk: [high]}, force: {providers: [provider-a, provider-b], model: model-large, effort: high},
     fallback: none}
```

- A rule with `providers` blocks switching to anyone else, as a rule with `provider` does; `blocks_fallback: false` lifts that.
- `fallback: none` says the same in words. `fallback: [c, d]` lets those providers take over, in that order, when no named one can; each
  keeps the effort, and the model if it lists it, else runs its first model that no rule vetoes. `fallback` replaces `blocks_fallback`;
  a rule that blocks wins over one that lists. The command line, which knows no provider's models, switches only to a setting
  measured with the forced model.
- A cell with `providers` and no rule tries them first and then switches as without the list.
- When the work waits, `status` names the rule.

## In the running factory

The coordinator asks for every agent it starts. The attempt is the round of the request: a failed gate, a review that asks for changes, a
rejected batch or a `retry` of a person begins the next one; a crash or a lost machine does not. So a request that came back gets the
stronger effort or model by itself, and `astronous why` shows the change. The conversation goes on when the `resume` of the adapter names
what changed; otherwise the stronger builder starts a new one from the commit and the findings. Put the models of your providers in
`defaults` and `ladders`: a model no provider has falls back to the first one its provider lists that no `forbidden` rule vetoes. The
work waits, and says why, when the rules veto every listed model, or veto the model of the matrix and every one of the ladder. It also waits, without falling back, when the matrix names a provider that is not
configured and any `forbidden` rule matches the work.

`validate` and `reload` warn, with the line, about what would be dropped in silence: an adapter that names `{model}` or `{effort}`
neither in `start` nor in `environment` while the policy can choose more than one; a cell, rule or ladder naming a provider or model
that is not configured; a ladder that climbs from a cell into a model its provider does not list; a role of the flow with no cell that
resolves. For the bundled matrix the line is that of `providers`. `astronous why` shows, on each agent started, what the policy decided
and what the command receives: of `resume` when a conversation goes on, and of `start` if the machine cannot go on with it.

## Configuration

`$ASTRONOUS_HOME/config/model_policy.yaml`, else the bundled `default_policy.yaml`. Kinds, roles and risks are free names; the bundled file shows every key.

```yaml
risk_levels: [low, medium, high]    # the last is the strict level
default_risk: medium
efforts: [low, medium, high, max]
ladders: {effort: [low, medium, high], model: [model-small, model-large]}
required: [{id: payments-strong, when: {kind: [payments]}, force: {model: model-large, effort: max}}]
forbidden: [{id: no-tiny-reviewers, when: {role: [code]}, models: [model-tiny]}]
```
Account state is the `forecast.json` of `usage`, or a file of the same form; a provider not listed is usable. `running` is the agents not yet in `used`, and `recent` says how many
minutes ago the account ran a project and role:

```yaml
accounts:
  - {provider: provider-a, account: account-a, used_pct: 40, status: ok, running: 2,
     recent: [{project: web-shop, role: builder, minutes: 12}]}
```

`expected_use_per_task`, `affinity_tolerance_pct` and `cache_ttl_minutes` are policy keys (defaults 2, 5 and 60).

## API and command line

```python
decision = choose(Request(kind="web", role="builder", task_id="t1", project="web-shop"), load_policy(path), read_history(path), availability)
```

`python3 -m astronous.routing.model_policy [--policy FILE] [--history FILE] {choose,record,table,check}` (the two options come before the subcommand); `choose` prints JSON and takes `--project` and
`--account` (the account the task already used). Exit: 0 run, 1 refused, 2 wait.
History is one JSON record per line, written by `record` or `append_outcome`, which refuse a record the file could not
read back (empty text, negative or non-finite number). Numbers in the policy, the history and the account file must be finite. `attempt` is 1 or more.
## Limits

- `validate` and `reload` check only the first provider of a `providers` list in a cell, and none of the list of a rule or of `fallback`.
- The model ladder is one list for all providers; a provider that lacks a ladder model needs its own rule.
- Switching provider uses only settings measured for the same kind and role.
- The caller keeps `running` and `recent` up to date; two requests decided in the same instant without it still tie.
- Quality is a plain rate with a minimum sample size, not a confidence interval.
