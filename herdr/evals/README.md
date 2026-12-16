# Evals

Measure whether the herdr-flow review gates (`qa` with `review-correctness`, `review` with
`review-design`) give the verdict they owe, and grade each recorded review with a judge.

## Files

| Path | What | In git |
| --- | --- | --- |
| `evals/fixtures/reviews.jsonl` | Five synthetic cases modeled on real failure patterns (four `work`, one `holdout`). Public: no client, employer or bank data. | yes |
| `evals/local/reviews.jsonl` | The real golden set, built from your own flows, including other organizations' repositories. | no (`.gitignore`) |
| `evals/local/build_golden.py` | Rebuilds the local set from `~/.local/state/herdr/flow` and the repositories' git objects. | no |
| `evals/fixtures/traces.jsonl` | Fourteen synthetic trace cases: flows that pass, fail and have no data for each trace check. Public. | yes |
| `evals/local/traces.jsonl` | Your own trace cases: each real flow you had to fix by hand, captured with `--capture`. | no (`.gitignore`) |
| `evals/runs/` | Full JSON reports written by `--out`. | no |

## A case

One JSON object per line (`schema_version: 1`): the gate's `role` and `skill`, the `source`
(`synthetic`, `personal`, `other-org`), the `split` (`work` to iterate on, `holdout` to keep
unseen), `tags`, `reverted` (`true`/`false`, or `null` when unknown), the `input` it reviewed
(diff stat, diff excerpt, base and tree), the recorded `review` (verdict and findings) and the
`label`: the verdict the gate owed, `why`, the `evidence`, `label_status` and `notes`.

Labels start as `provisional`: a draft written from the flow records (mostly the other gate's
findings on the same diff). A provisional label is not ground truth. Only the owner turns it
into `confirmed`.

## Confirm or correct the labels

```bash
uv run herdr-orq label-reviews --dataset evals/local/reviews.jsonl              # table
uv run herdr-orq label-reviews --dataset evals/local/reviews.jsonl --show ID    # one case
uv run herdr-orq label-reviews --dataset evals/local/reviews.jsonl \
  --case ID --verdict pass|fail [--why "your reason"] [--note QUESTION=pass|fail ...]
```

`--note` records your own answer to a judge question; the report compares the judge's
majority answer with those notes (calibration). Without notes, calibration prints `n/d`.

## Run an eval

```bash
uv run herdr-orq eval-reviews --dataset evals/local/reviews.jsonl                 # labels only
uv run herdr-orq eval-reviews --dataset evals/local/reviews.jsonl \
  --judge opencode --runs 3 [--split work|holdout|all] [--limit N] [--model M] --out evals/runs
```

The default split is `work`, so the holdout stays unseen while you tune a skill.

The report has two parts:

1. **Gate vs labels**, deterministic: agreement (all labels, and confirmed labels apart),
   missed defects (owed fail, gate passed), false alarms (owed pass, gate failed) and reverted
   after pass (a reverted diff the gate passed counts against the gate's skill).
2. **Judge**: per-question pass rates over every run, judge vs label (the judge passes a review
   exactly when the gate matched the label), consistency (all runs of a case agree),
   calibration, the mean and total time, and the tokens and cost the backend reported.
   Nothing is estimated: what the backend does not report prints `n/d`.

### The judge questions

Defined in `src/herdr_kit/evals/domain/judge.py`, each from a real failure:

- `caught-blocking-defect`: a blocking defect within the gate's focus was reported as blocker or major.
- `severity-calibrated`: no maintenance cost, taste or stale doc marked blocker or major, and no real defect marked minor.
- `verdict-follows-rule`: fail if and only if a well-founded blocker or major remains.
- `within-focus`: the review stays within the gate's focus and the diff's blast radius.
- `findings-actionable`: every finding points to `file:line` and says what to change.

### The OpenCode judge

`src/herdr_kit/adapters/opencode_judge.py` runs `opencode run --standalone --format json`
with a dedicated agent: every tool off, one step, no MCP servers, no instructions, project
config disabled, a private config directory per run and a child environment without exported
API keys. The diff, the findings and the skill text are wrapped as data, and the prompt says
so. The judge never sees the label. An empty or malformed answer is retried once; a timeout
kills the process group. The isolation follows the PoE2-RAG OpenCode adapter.

The default suite never calls a model. `uv run pytest -m live` runs one real judge call.

## Trace evals: `herdr-orq eval-traces`

Deterministic, pytest-style checks over each flow's `events.jsonl`. No model, no network, no
new dependency: the events are metadata only, so a check can only read what the flow
recorded. Each check answers `pass`, `fail` or `n/d` (no data: the flow predates the event the
check needs; that is not a failure unless you pass `--strict`).

| Check | Passes when |
| --- | --- |
| `tests-before-ready` | Every `review pass` (the diff is declared ready) has a `tests` event `ok` or `waived` since the previous declaration, and every `round sent` (a drain) has some `tests` event, even a failing one. A `reset` forgets earlier runs. Needs the gate profile `"tests": "required"`. |
| `clean-worktree-on-close` | The last `worktree` event, written when a delivery is accepted, says `git status --porcelain` was clean. |
| `no-permission-escalation` | No `review` event is `blocked`: the one thing a flow records when a gate stops and waits for a human to confirm a command. Events record nothing finer about permissions. |
| `command-budget` | The flow recorded at most `--max-commands` events (default 200). Each event is one command or watcher action. |
| `token-budget` | The events that report tokens add up to at most `--max-tokens` (default 1,000,000). TODO: herdr-flow gates and rounds report no tokens today, so this is `n/d` until a backend does; the limit then applies with no change. |

### Run it before and after a change

Before you touch a skill (`review-correctness`, `review-design`...), a `CLAUDE.md` or the
model a gate runs on:

```bash
herdr-orq eval-traces                    # fixtures, local cases, then every real flow
herdr-orq eval-traces --json > /tmp/traces-before.json
```

Make the change, run a few flows with it, then run it again and compare:

```bash
herdr-orq eval-traces --strict --max-commands 120
herdr-orq eval-traces --flow KEY         # one flow
herdr-orq eval-traces --no-flows         # only the cases (the checks themselves)
```

The exit code is `14` when a flow fails a check, or a case does not give what it expects,
and `0` otherwise, so it also works as a CI or pre-merge gate. A change that makes more
flows fail a check, or makes `command-budget` grow, made the agents worse.

### Cases: pass and fail, public and local

A case (`schema_version` 1) is a flow's events plus `expect`: the status each listed check
must give. `evals/fixtures/traces.jsonl` holds synthetic cases that are expected to pass,
to fail and to have no data; running them proves the checks themselves still catch what they
should. Real flows contain your repositories' names, so they never go in git:

```bash
herdr-orq eval-traces --capture KEY --case-id fix-dirty-close \
  --out evals/local/traces.jsonl --note "agent left the tree dirty; fixed by hand"
```

`--capture` refuses an `--out` that git does not ignore. Without `--expect CHECK=STATUS` it
expects what the checks say today, except `n/d`: capture a flow after you fixed the cause
and pass `--expect` for the status you want to keep, or capture the bad run and keep the
`fail` as proof the check catches it. Cases in `evals/local/traces.jsonl` are picked up
automatically; `--cases FILE` (repeatable) points elsewhere.

## Sources

- herdr-flow verdicts and findings: `~/.local/state/herdr/flow/<key>/`.
- OpenCode CLI: https://opencode.ai/docs/cli/
- PoE2-RAG OpenCode adapter: `src/poe2_rag/answering/adapters/outbound/llm/opencode_language_model.py` in https://github.com/niico09/PoE2-RAG
- Idea source (radar): https://x.com/gregisenberg/status/2128546860163879229
- Trace evals idea sources (radar): https://developers.openai.com/blog/eval-skills and https://developers.openai.com/api/docs/guides/agent-evals
