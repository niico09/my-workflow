# Review evals

Measure whether the herdr-flow review gates (`qa` with `review-correctness`, `review` with
`review-design`) give the verdict they owe, and grade each recorded review with a judge.

## Files

| Path | What | In git |
| --- | --- | --- |
| `evals/fixtures/reviews.jsonl` | Five synthetic cases modeled on real failure patterns (four `work`, one `holdout`). Public: no client, employer or bank data. | yes |
| `evals/local/reviews.jsonl` | The real golden set, built from your own flows, including other organizations' repositories. | no (`.gitignore`) |
| `evals/local/build_golden.py` | Rebuilds the local set from `~/.local/state/herdr/flow` and the repositories' git objects. | no |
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

## Sources

- herdr-flow verdicts and findings: `~/.local/state/herdr/flow/<key>/`.
- OpenCode CLI: https://opencode.ai/docs/cli/
- PoE2-RAG OpenCode adapter: `src/poe2_rag/answering/adapters/outbound/llm/opencode_language_model.py` in https://github.com/niico09/PoE2-RAG
- Idea source (radar): https://x.com/gregisenberg/status/2128546860163879229
