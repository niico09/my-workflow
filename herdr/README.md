# herdr-kit

Tooling around [herdr](https://herdr.dev) flows: bootstrap a parent workspace of repos,
plan a task graph with an LLM, orchestrate parallel `herdr-flow` worktree flows, and verify
the result end to end. It grows out of the single-file `herdr-flow` script, migrated here
behind characterization tests (see `legacy/`).

## Architecture

Screaming + hexagonal: one package per feature, each with a pure `domain` and an
`application` layer; ports in `shared/ports`, implementations in `adapters`, wiring only
in `cli`. `import-linter` enforces these rules (`pyproject.toml`).

```text
src/herdr_kit/
├── workspace/       # classify repos under a parent dir, cache context  (domain/, application/)
├── planning/        # intent -> validated task DAG via an LLM planner   (domain/, application/)
├── orchestration/   # schedule and dispatch tasks as parallel flows     (domain/, application/)
├── flow/            # findings relay with a hard round cap (herdr-flow) (domain/, application/)
├── verification/    # E2E on an integration worktree, evidence          (domain/, application/)
├── harness/         # every prompt sent to a model, versioned as data   (domain/, builtin/)
├── shared/ports/    # abstract ports the features depend on
├── adapters/        # herdr, git, gh, LLM CLIs, filesystem implementations
└── cli/             # composition root: entry points wire adapters into use cases
legacy/              # frozen herdr-flow script: the behavioral reference
tests/characterization/  # freezes legacy behavior (golden files in golden/)
```

## Harness

Every text herdr-kit sends to a model (planner, herdr-init digests and summaries, E2E
brief and executor, the developer contract, gate briefs, delivery and orchestrator
prompts) lives in a **harness**: a directory with a `harness.toml` and one file per
template. The bundled one is `src/herdr_kit/harness/builtin/`.

- Templates use `$name` / `${name}` placeholders (`$$` is a literal `$`). Each template
  declares its placeholders in `harness.toml`; a text that uses an undeclared one, or
  leaves a declared one unused, is refused when the harness loads. One trailing newline
  of each file is ignored.
- A harness is identified as `<name>@<version>+<digest>`, where the digest is a short
  sha256 of all its files: any edit changes the id, even under the same version.
- Select another harness with `--harness DIR` (`herdr-orq plan|run|resume|verify`,
  `herdr-init`) or `HERDR_HARNESS=DIR` (all three commands, including `herdr-flow`).
  Without either, the bundled one is used. An invalid harness is a usage error before
  anything is written (`herdr-flow` reports it as a flow error).
- `herdr-orq` writes the harness id into every `agent_call` journal entry
  (`detail.harness`), so run outcomes can be compared per harness.
- Control signals and evaluation stay in code on purpose: the stacked-delivery marker
  herdr-flow matches, and the review judge's prompt and questions (the eval is the metric
  a harness is measured by, so a harness must not be able to change it).
- `tests/golden/prompts/` pins what the bundled harness renders, byte for byte;
  `UPDATE_GOLDEN=1 uv run pytest tests/...` rewrites them after an intended change.

To try a variant: copy `src/herdr_kit/harness/builtin/` somewhere, edit it, bump
`version`, and pass it with `--harness`.

## herdr-flow additions

The packaged `herdr-flow` behaves like the legacy script (the characterization suite
runs against both) and adds:

- `herdr-flow arm <key> --task-file task.md`: stores the Markdown task in the flow state
  (`<state>/<key>/task.md`). The watcher's first message to the developer is the flow
  contract followed by the task, sent once; without `--task-file` the message is the
  legacy contract. Re-arming replaces (or clears) the stored task.
- The built-in harness ships the optional `flow.invariants` template as a brief to use
  in `--task-file` when changing critical stateful logic or invariants: an explicit
  valid/illegal state-transition table, a minimal Hypothesis `@given` property test
  over arbitrary event sequences, and reminders to assert observable behavior and
  illegal-transition rejection.
- `herdr-flow wait <key> --until pr|approved|capped [--timeout S] [--poll S] [--json]`:
  blocks until the flow has a PR (`pr_url` known, no delivery pending), is approved
  (every gate passed the processed diff, inbox empty) or is capped (the final round was
  reviewed and still has findings: `round >= max_rounds`, `reviewed_round >= round`,
  inbox not empty; a drain to the final round that is still prompting the developer is
  not capped yet). It only reads the flow state. The packaged watcher records
  `reviewed_round` after every finished review, not only on approval. Exit codes: `0` reached, `3`
  capped while waiting for `pr`/`approved`, `7` timeout, `1` usage/config error
  (all codes live in `herdr_kit.cli.exit_codes`). `--json` prints one object:
  `{"key", "until", "state": "reached|capped|timeout", "pr_url"?, "round", "elapsed_s"}`.
  `--timeout 0` checks once without waiting (herdr-orq polls flows this way).
- `herdr-flow arm <key> --agent-suffix <s>`: the flow's agents are `<worker>-<s>` and
  `<gate>-<s>` instead of names built from the branch, so a long descriptive branch
  never hits herdr's 32-character agent-name limit. `<s>` is `[a-z0-9]+` and must keep
  every name within the limit. The suffix is stored in `<state>/<key>/agent_suffix`
  before any agent starts, and every later command for that key (status, drain,
  review, verdict, gate and the pre-commit hook, wait, watch, down, post) resolves the
  same names; re-arming without the option keeps it. A suffix that another live flow
  of the same repo already uses is refused. Without the option nothing changes.
- `herdr-flow arm` refusing because the flow's agents are alive ("flow already armed",
  nothing applied) exits `12` instead of `1` (the message is unchanged), so callers
  tell it apart without reading stderr. The legacy script still exits `1`.
- Delivery rules enforced in code, not only in the prompt (packaged CLI only):
  - `arm` on a repo with `commit_key_prefix` refuses a branch without that card key
    (`demo@feat/login` with prefix `ACME` exits `1` before touching herdr) and says to arm
    `demo@acme-45-login` or use `herdr-orq plan --ticket ACME-45`. Repos without a prefix are
    unchanged.
  - A PR is only accepted as the delivery if it is `OPEN` and, when the repo has a key, its
    title carries it (`gh pr view --json title`). The check runs both when the watcher
    discovers the PR and when a delivery is asked for a PR that already exists. Otherwise `awaiting_pr`
    stays, `wait --until pr` does not reach (its text/JSON show `delivery_issue`), the reason
    is written to `<state>/<key>/delivery_issue` and the owner is notified once, with the
    exact command to run (`gh pr edit ... --title`, `gh pr reopen ...`).
  - A PR that is already `MERGED` is not a delivery (herdr-flow never merges):
    `herdr-flow accept-delivery <key>` confirms the PR the flow found (e.g. one you merged
    yourself), stores it in `<state>/<key>/delivery_accepted` and ends the wait. It refuses
    when no delivery is pending. `reset` forgets both `delivery_issue` and
    `delivery_accepted`: they belong to the task that ended.
  The round cap is untouched: it was already an `if`, not a prompt.
- At the round cap (`drain` exits `3`, nothing else changes) the flow also writes
  `<state>/<key>/IMPOSSIBLE.md`, and herdr-orq writes `runs/<id>/IMPOSSIBLE/<task>.md` for a
  task whose flow capped (journaled as `impossible`). Both are local only: the flow file
  lists the task brief's path, the diff hash, each gate's verdict, the *names* of the pending
  findings and where to look; the run file lists the task, its brief path and acceptance
  criteria. No prompts, diffs or finding bodies, and anything credential-shaped is masked
  (`***`). A later cap overwrites the file with the latest state; the cap notification names
  its path.
- Every flow keeps `<state>/<key>/events.jsonl`: one line per event with a time, an actor
  (`owner`, `flow` or a gate role), an action (`arm`, `post`, `verdict`, `gate`, `tests`, `scope`,
  `worktree`, `review`, `round`, `cap`, `delivery`, `accept-delivery`, `reset`), a result and,
  when it applies, the round. Timed stages (each gate prompt, the review cycle, each round sent) also carry
  `duration_ms`, and `input_tokens`/`output_tokens` when the agent reports them (herdr does
  not report them for gates today).
  The vocabulary is closed and there is no field for a prompt, a diff, a finding or a secret
  (an unrecognised line is ignored on read; writing never breaks the command).
  `herdr-orq report --flows [--flow-state-dir DIR]` adds counts from those logs (rounds sent,
  caps, deliveries asked, blocked and accepted, owner actions), latency per stage, tokens
  when known, and outcome rates (reviews passed, first review passed, flows capped, mean
  rounds, deliveries); without `--flows` the report is unchanged.
- A gate cannot pass "in a vacuum". In `gate_profiles` (flow.json), `"tests": "required"` on
  a gate (normally `qa`) makes every `herdr-flow verdict <key> <role> <diff> --pass` need
  `--tests-output FILE` (`-` for stdin): the output of the suite run on that diff. herdr-flow
  reads the runner's summary (pytest, Jest, Vitest) and turns the `pass` into a `fail`, with a
  finding for the developer, when the suite executed 0 tests, executed fewer than the base,
  or left no readable output. Skipped tests do not count as executed. A change that only
  touches docs, config or assets is waived. The count of the base is
  `<state>/<key>/test_baseline`: set it from a run on main or on the merge-base with
  `herdr-flow tests-baseline <key> --tests-output FILE`, and it only ever rises after that
  (every accepted `pass` raises it to its count); `reset` and `down` forget it. Without a
  recorded base only "more than 0" is demanded. `"tests": "warn"` on another gate (normally
  `review`) adds a minor finding, never a failure, when the change touches code and no test.
  Without the key nothing changes. Both write a `tests` event (`ok`, `waived`, `fail` or,
  for the warning, `issue`), and closing a delivery writes a `worktree` event (`ok` when
  `git status --porcelain` is clean).
- Optional `pre_review_checks` on a repo entry in `flow.json`: deterministic commands
  (`name`, `cmd`, optional `timeout_s`, `mode: required|warn`, `kind: generic|tests`)
  that run before `herdr-flow review` and the watcher cycle prompt any LLM gate. A
  required failure writes `precheck-<diff>.md` to the flow inbox and bounces straight
  back to the developer without waking reviewers; a `warn` failure only adds a minor
  finding. Run them manually with `herdr-flow precheck <repo> [--cwd DIR] [--dry-run]`
  (exit `4` on blocking failures). Without the key nothing changes.
- Optional `"precheck_baseline": true` (in `defaults`, or on a repo entry, which wins) tells
  failures of the diff from failures of the environment or the base. When a required check
  fails, the checks run again on the merge-base with the base branch. If every blocking
  failure is the same there, the developer is not prompted and no round is spent: you get a
  notification, the details are in `<state>/<key>/PRECHECK_BLOCKED.md`, and the `precheck`
  event is `blocked`. Fix it and run `herdr-flow precheck <key>`: unless the base still fails
  the same way, the watcher takes the diff again. "The same" is strict: same exit code or
  timeout, and every line the candidate reports is also reported by the base (positions,
  times and passing tests aside). A new error, or any doubt, goes to the developer as usual,
  with a note on the checks the base fails too. The base runs in a throwaway bubblewrap
  overlay on the same path, with the installed dependencies, and nothing it writes reaches
  the checkout or its git folder. A diff that touches a dependency manifest, a lockfile, a
  Prisma schema or a submodule is never compared, because what is installed may be its own.
  It needs `bwrap` 0.11 or later; without it every failure goes to the developer. A failed
  precheck takes up to twice as long. Known limit: other ignored output (a stale build) that
  no configured check rebuilds still comes from the diff.
- Optional `"spec": "required"` on a gate profile (`defaults.gate_profiles.qa` or
  `.review` in `flow.json`) anchors that gate to the task: when the flow was armed with
  `--task-file` and the stored task has an `## Acceptance criteria` section, the gate brief
  lists the task path and every criterion, and asks the gate to mark each one `met`,
  `unmet` or `unverifiable` with evidence. The rule is strict: the gate records
  `herdr-flow verdict <key> <role> <diff> --pass|--fail --spec-unmet N`, where `N` counts
  unmet and unverifiable criteria, and a `--pass` with `N` above 0 is stored as a `fail`
  with a blocker finding `<role>-spec-<diff>.md`. Flows armed without a task file, tasks
  without acceptance criteria, and gates without the key are unchanged.
- Optional `"scope": "warn"` on a gate profile (normally `review`) compares the diff with
  the paths the task declared. `herdr-orq plan` writes each task's `touches` into the task
  file as a `## Touches` list (a hand-written `--task-file` can carry the same section). When
  the gate records its verdict on that exact diff, every changed path no touch covers is
  listed (up to 20) in one minor, informative finding (`warn-scope-<diff>.md`); the verdict never changes. A touch
  covers itself and everything under it, `.` is the whole repo, and `*`/`**` work as globs.
  Tests and prose docs (`.md`, `.rst`, `.adoc`) are always in scope; config, lockfiles and CI
  are not. Each check writes a `scope` event (`ok` or `issue`), so its noise can be measured.
  Flows without a task or without touches, and gates without the key, are unchanged.
- PR review guide: the delivery prompt (single or stacked PRs) ends with a block asking
  the developer to add a `## Before you read the diff` section to each PR body, after the
  summary and before `Review herdr-flow`: `Hardest to undo if wrong` (irreversible or
  high-blast-radius changes such as migrations, auth, data deletion, billing or public
  contracts, or `None`), `What was checked` (concrete commands and checks), `Not checked`
  (gaps and unverified assumptions) and `Decisions & departures`. When
  `implementation-notes.md` exists and is not empty, the block includes its path and
  content (capped and masked like the gate section) so the developer folds the recorded
  departures into `Decisions & departures`. The frozen legacy script does not send this
  block; the characterization suite drops it before comparing the package with the legacy
  golden.
- Implementation notes: the developer's first message (the flow contract, with the task
  when armed with `--task-file`) ends with an instruction to log departures. If it must
  depart from the task or makes a non-trivial design or safety decision, it takes the
  safer option, appends a short note (what changed and why) to
  `<state>/<key>/implementation-notes.md` and keeps going; with no departures it does not
  create the file. The log lives in the flow state, never in the client repo. When it
  exists and is not empty, every gate brief (`qa` and `review`) ends with an
  `Implementation notes (read first)` section with the path and the notes (capped at 4000
  characters, secrets masked); otherwise the briefs are unchanged. `reset`, `down` and a
  re-arm start a new task and delete the previous task's notes.
- Optional `verify` on a repo entry runs a real UI/API verification command with the prechecks
  (`cmd`, `feature_map`, `artifacts_dir`, `timeout_s`, `mode`). Start with
  [the feature-map template](docs/templates/feature-map.md) and
  [the verify CLI guide](docs/templates/verify-cli.md). For durable trade-offs and
  measurable outcomes, see
  [the design-principles template](docs/templates/design-principles.md) and
  [the project-goals template](docs/templates/project-goals.md).
  herdr-flow collects up to 50 sorted
  artifact paths written during this run (older files are left alone and not listed), redacts secrets
  (values of secret-named environment variables and of the repo's `.env`), stores a compact summary in the flow state, and appends a
  `Verification` section with outcomes and local artifact paths to the PR delivery prompt.
  Once that summary exists for the diff under review, every gate brief ends with a
  `Runtime verification evidence` section: the summary path, each check's outcome, the
  feature map and the artifact paths, so reviewers inspect the runtime evidence before
  their verdict. Without a readable summary for that exact diff the brief is unchanged.
  `herdr-flow review` builds the briefs after its precheck, so they carry the summary of
  the verification that just ran.
- `herdr-orq traces [--flow KEY] [--exporter otlp|console] [--endpoint URL]` rebuilds one
  trace per flow from `events.jsonl` (a root `herdr.flow` span and one span per event, with
  OpenInference and OpenTelemetry GenAI attributes) and exports it. It needs the optional
  dependency group: `uv sync --group observability`. To look at them in Phoenix, on this
  machine only:

  ```bash
  PHOENIX_HOST=127.0.0.1 uv run --group observability phoenix serve   # leave it running
  uv run --group observability herdr-orq traces                       # project "herdr-flow"
  # open http://127.0.0.1:6006
  ```

  Only flows that ran after this change have an `events.jsonl` with durations.
- `herdr-orq eval-traces` runs deterministic checks over each flow's `events.jsonl` (tests
  before ready, clean worktree on close, no permission escalation, command and token budget),
  against public synthetic cases and your own local ones, and exits `14` on a failure. See
  [evals/README.md](evals/README.md#trace-evals-herdr-orq-eval-traces).
- `herdr-orq eval-dataset build --repo OWNER/REPO [--repo-path PATH] [--since YYYY-MM-DD] [--limit N] [--clean-ratio R] [--holdout 0.2] --out evals/local/<repo>.jsonl`
  mines merged fix/revert PRs (read-only via `gh` + local `git blame`), traces each bug back to
  the PR that introduced it, pairs comparable clean PRs to measure false positives, assigns a
  deterministic `work`/`holdout` split, redacts secrets, and writes a local gitignored JSONL
  dataset. `herdr-orq eval-skill-ab` scores those cases at the root-cause level (recall,
  precision, grouped FP/clean PR, separate diagnosis vs suggested-fix grades, and per-split
  breakdown) and logs the metrics to LangSmith when `--langsmith-dataset` is passed.
- `herdr-orq label-reviews` and `herdr-orq eval-reviews` label review cases and score the
  gates against them, optionally with an OpenCode judge. See [evals/README.md](evals/README.md).
  `herdr-orq report --with-reverts [--reverts-repo OWNER/REPO]` adds the revert rate: of the
  newest 100 merged PRs (`gh pr list`, read-only; the only `gh` call the report makes and only
  with the flag), how many a PR titled `Revert "<title>"` names. It is a title heuristic, so
  it prints `n/d` when `gh` fails or nothing merged; the JSON carries counts, never titles.

### Manual arm and merge policy

- `herdr-flow arm` stays manual by design, and `herdr-flow` never auto-merges pull
  requests: a human always reviews and merges.
- Maturity criterion before adding any automatic triggers on top: flows consistently
  finish in 0–1 correction rounds with green verification artifacts across consecutive
  runs.

## herdr-init

`herdr-init [PATH=.] [--dry-run] [--force] [--no-llm] [--register] [--config PATH]` profiles the git repos directly
under a parent directory and caches what agents would otherwise re-explore:

- `PATH/.herdr/manifest.json`: per repo its kinds (backend, frontend, e2e, qa,
  library, infra, unknown; several are possible), the evidence behind them, stack,
  dev/test/e2e commands, branch, base branch and head sha; for a `qa` harness (a
  `scripts/client-up.sh` or `manifests/*.json` together with `agents/qa-tester.md` or
  `templates/findings.md`) also a `qa` object with its client manifests and up
  script; plus an index of the parent's own
  top-level files with a category and a short summary, and one `folder` entry per
  non-repo folder (e.g. a static site) summarized from a bounded bundle: its file
  listing, up to three small prose files and the names in a `package.json`. Files
  inside such folders are not indexed one by one.
- `PATH/.herdr/context/<repo>.md`: a context digest per repo, written by Claude
  (`claude -p --model opus`, read-only tools) with `pi` as a sticky fallback once
  Claude reports a quota or rate limit. `--no-llm` writes deterministic digests.

When `PATH` is itself a git work tree, `.herdr/` is appended once to its local
exclude file (`git rev-parse --git-path info/exclude`), never to `.gitignore`, and the
output says so. `--dry-run` leaves it untouched.

Classification is rule-based on the committed tree (`git ls-tree`); the LLM only
refines repos no rule recognizes. Re-runs regenerate a repo only when its head sha or
signals change (or its digest is missing) and a document only when its content hash
changes (a folder only when its listing or bundle files change); `--force` regenerates everything and `--dry-run` prints the plan without
writing or calling an LLM. Exit codes: `0` done, `8` done but some LLM steps fell back
to deterministic output (listed as warnings), `1` usage error.

`--register [--config PATH]` (default `~/.config/herdr/flow.json`, the same file
herdr-flow reads) adds the parent under `parents` (`path`, `repos`, and `back`/`front`
when exactly one repo has that side) and each new repo under `repos` with key = slug of
its folder, worker `<key>-1`, gates `<key>-qa`/`<key>-review`, `path`, `parent` and
`side`. It only adds: existing keys and values are never changed or removed, a repo
already configured under another key (same `path`) only gains missing fields, and a
repo whose key or agent names clash is skipped and reported. Only development repos
(backend or frontend) are registered: QA harnesses, e2e-only, library, infra and
unknown repos stay in the manifest but are skipped with a reason
(`skipped qa-lab: qa is not a development repo`). The merged document must
pass herdr-flow's validation, and the previous file is copied to
`flow.json.bak-<UTC timestamp>` before it is replaced. With `--dry-run` it only prints
the changes.

Secret-like files (`*.p8`, `*.pem`, `*.key`, `.env*`, `*secret*`, `*credentials*`,
`id_rsa*`, keystores, database dumps) and binaries are never read, hashed or sent to an
LLM: they are listed by path only. Digest agents run with those paths denied
(Claude `Read(...)` deny rules). `pi` cannot deny paths, so once the run has fallen back
to `pi` it gets no tools: herdr-init hands it a pre-filtered bundle in the prompt instead
(a tree of the committed files and the heads of README/CLAUDE.md/AGENTS.md,
`docs/*.md`, manifests and entry points, at most 48 KiB, never secret-like or binary
files). Symlinks leading outside
the parent are ignored.

## herdr-orq

`herdr-orq` turns an owner's task into a persisted, resumable run: it plans the work,
arms one herdr-flow flow per task, waits until every task has an open PR, then
integrates the PRs locally and verifies them end to end.

- `herdr-orq plan "<task>" [--parent PATH=.] [--ticket KEY-123] [--explore] [--model M]
  [--pi-model P] [--config PATH] [--json]` creates
  `PATH/.herdr/runs/<run-id>/` (`<run-id>` = `YYYYMMDD-HHMMSS-<task slug>`) and asks
  Claude (`claude -p --model opus`, `pi` as a sticky fallback on quota) for a plan: a
  scope, an optional API contract shared by every task, and a DAG of tasks (repo,
  branch, dependencies, touched paths, Markdown brief, acceptance criteria). The planner
  gets the manifest, the context digests and the doc summaries inline and runs without
  tools; `--explore` lets Claude read the parent read-only (secret-like files denied),
  and is ignored on `pi`, which cannot deny paths.
- When the parent directory has a `project-goals.md` or a `design-principles.md`
  ([goals template](docs/templates/project-goals.md),
  [principles template](docs/templates/design-principles.md)), the planner gets them in full
  instead of their summary: up to 16 KiB each, credentials masked, read when planning starts.
  With goals, each task names the one it advances and, when the goal's verification command
  runs in the task's repo, includes it as acceptance; the threshold is only required from a
  task that can meet it alone. A file that exists but cannot be read stops the plan (exit
  `1`). Without those files the prompt says nothing about goals. A custom harness needs the
  `planning.guidance` template.
- The answer is validated before it is kept: 1 to 12 tasks with unique slug ids,
  known and acyclic dependencies, only backend/frontend repos of the manifest (never QA
  or e2e-only), slash-free lowercase branches of at most 60 characters unique per repo,
  agent suffixes that keep every herdr-flow agent name (`<worker>-<suffix>`,
  `<gate>-<suffix>`) within herdr's 32-character limit, and tasks of one repo with
  overlapping `touches` ordered by a dependency. An invalid answer goes back to the
  planner once with its violations.
- Each task's agent suffix is `<ticket number><task id without dashes>` (`ACME-123`,
  `t1` -> `123t1`), or `<run token><task id>` without a ticket (the run token is the
  run's `HHMMSS`). Without a ticket the plan is validated against a full 6-character
  token. Keep task ids short; branches stay descriptive.
- With `--ticket ACME-123` and a `commit_key_prefix` of `ACME` on the repos in
  herdr-flow's config, every branch is `acme-123-<slug>`; a ticket with another prefix
  is refused.
- A run directory holds `state.json` (phase, backend in use, when the fallback
  activated, last error), `plan.json`, `contract.md`, `tasks/<task-id>.md` (the brief a
  developer agent will receive) and `events.jsonl` (append-only journal of transitions
  and backend switches). A switch to `pi` is also announced as a herdr notification
  (best effort).
- Progress: `plan`, `run`, `resume` and `verify` print one line on stderr for each event
  their run journals (`herdr-orq [HH:MM:SS] phase planning -> planned`, `t1: pending ->
  armed`, `t1: round 1 (developing)`, `planner answered (claude opus, 6213 output
  tokens)`, `verification passed: <report>`...), so a long wait is never silent. stdout,
  and so `--json`, is unchanged; only identifiers, states and counts are printed, masked
  like the reports. `show`, `list`, `report`, `failures` and `gate` print no progress.
- `herdr-orq run "<task>" [plan options] [--yes] [--max-parallel N] [--poll S=30]
  [--timeout S]` plans, prints the plan, asks for confirmation on a terminal (`--yes`
  skips it; without a terminal `--yes` is required), then dispatches and waits:
  - a task is ready once every task it depends on has an open PR, so a contract-first
    back and front start together; at most `max_parallel` flows are armed or
    developing at once (`--max-parallel`, else flow.json `defaults.max_parallel`,
    else 3);
  - a task whose ancestor in the same repo has a branch stacks on it (its PR targets
    that branch, the latest one in dependency order); otherwise it targets the repo's
    `base_branch` from flow.json, else the manifest's base branch;
  - each flow is `herdr-flow arm <repo>@<branch> --task-file runs/<id>/tasks/<task>.md
    --agent-suffix <suffix> --base <base>` (the task file includes the API contract),
    then polled with `herdr-flow wait --until pr --timeout 0 --json`;
  - a capped flow (`CAPPED`) or a herdr-flow failure (`FAILED`) is notified through
    herdr and blocks the tasks that depend on it (`BLOCKED`); independent tasks go on;
  - a run that ended `failed` because tasks were capped or failed is recoverable: once
    a human decided on those flows, `herdr-orq resume <run-id>` polls each of them once
    (`show` prints this hint). A flow with a PR now -> `PR_OPEN`; a capped flow
    developing again -> `DEVELOPING` (a failed task only recovers with a PR: its arm may
    never have created a flow); their blocked descendants go back to `PENDING`, the run
    goes `failed -> waiting` and dispatch, wait and verification continue. When nothing
    moved the run stays `failed` with the same error (exit `11`). Each re-check is
    journaled (`repoll` in `events.jsonl`);
  - the run moves `planned -> dispatching -> waiting -> integrating` once every task
    has a PR, or to `failed` when nothing is left to do and some PR is missing. Task
    statuses and every change are persisted each tick (`state.json`, `events.jsonl`).
  `--trust-repository` arms the flows of repos registered in flow.json with herdr's
  `--trust-repository` (herdr's Git trust is remembered for the repository, not just
  the new worktree, so it is opt-in and only for repositories you have verified).
  herdr-flow is the one installed next to herdr-orq (else on `PATH`). Dispatching
  needs `HERDR_WORKSPACE_ID` (run it from a herdr pane): each flow's worktree opens as
  a tab of that workspace.
  A new flow worktree (`herdr-flow arm <repo>@<branch>`, which herdr-orq dispatches)
  starts from its base branch fetched right then: `git fetch origin <base>`, then the
  branch is created from `origin/<base>`, where `<base>` is `arm --base`, else the
  repo's `base_branch` in flow.json, else origin HEAD. The main checkout is never
  pulled or touched. A failed fetch stops `arm` before any worktree is created; a repo
  without an `origin` remote starts from its local base. Reopening an existing
  worktree fetches nothing and leaves its branch as it is.
- Once every task has an open PR, `run` goes on to verify (`integrating -> verifying
  -> done|failed`):
  - **integration**: for every development repo of the parent, a worktree at
    `runs/<id>/integ/<repo>` on a local `integ/<run-id>` branch from the repo's base
    (`origin/<base>` after a best-effort fetch, else the local base), with every task of
    that repo merged `--no-ff` in dependency order (a stacked branch after the one it
    builds on). A task is merged from the head branch of its recorded PR, read with
    `gh pr view <url> --json headRefName,baseRefName,state,headRefOid` and fetched with
    `git fetch origin <head>`: when herdr-flow delivered a large diff as a chain of
    stacked PRs, the recorded PR is the top of the chain and its head contains every
    part. Only a task without PR merges its own branch. A PR that cannot be read, or an
    open PR whose head cannot be fetched, fails the run (never a fallback to the first
    part). The PR's state is checked before any fetch, since GitHub may have deleted a
    merged PR's branch: a PR merged into the base is skipped with a note (merge commit or
    squash alike); one merged into another branch (a lower part of a stack) is skipped
    only if the base contains its head commit, else it fails the run; a PR closed without
    being merged fails the run. The report lists, per task, the PR, the ref merged and whether it was a stack
    top; `herdr-orq show` prints it as `integrated from: <ref> (stack top)`. A repo no
    task touched gets a worktree detached at its base. A merge conflict is aborted and
    fails the run: nothing is resolved automatically and nothing is ever pushed. Each worktree then gets its locked dependencies
    installed wherever it has a lockfile (husky off): `npm ci` for a `package-lock.json`,
    `pnpm install --frozen-lockfile` for a `pnpm-lock.yaml` (npm when a folder has both).
  - **stack**: when the parent has a QA harness (`herdr-init` records it), a worktree of
    it at `runs/<id>/qa` gets its client manifest (`manifests/<client>.json`, the only
    one or `--qa-client`) pointed at the integration worktrees (only `repos.be.local` and
    `repos.fe.local` change), then `bash scripts/client-up.sh <client> --keep` runs with
    `COMPOSE_PROJECT_NAME=herdr-<run-id>` until it prints `stack ready`
    (`--stack-timeout`, default 900s). A port the manifest declares that is already in
    use fails the step first (stop the dev stack and verify again). The stack is always
    torn down (recorded pids killed, `docker compose down -v` of the run's project) and
    its logs kept. Without a QA harness the stack is skipped.
  - **E2E** (needs a frontend repo classified `e2e`): before the stack and before any
    env file exists, the planner writes a short brief from the plan, the API contract,
    the acceptance criteria and the harness's `agents/qa-tester.md`, and `pi` with full
    tools, inside a bubblewrap sandbox (see below), writes `tests/<run slug>.e2e.ts` in
    the front's integration worktree (`--e2e-agent-timeout`, default 2700s). It cannot run
    the app; it may typecheck and lint. Once the env files are in place and the stack is
    up, herdr-orq runs `npm run <script> -- tests/<run slug>.e2e.ts --output
    .e2e/herdr-<run slug> --video=on --trace=on` itself (`--e2e-timeout`, default 1800s),
    where `<script>` is the front's `package.json` script that runs the agentic runner
    (`e2e run`): `test:e2e` when it does, else the first such script by name (e.g.
    `test:e2e:agentic` next to a Playwright `test:e2e`); `pnpm run <script> <args>` in a
    pnpm front. A front with no such script fails the E2E before any agent runs.
    the verdict is that exit code, never the agent's claim. A failed run gets exactly one
    repair round: the env files are removed, the sandboxed agent gets the redacted tail
    of the runner output (fix selectors and flow, never weaken assertions), the env
    files go back and the test runs once more. Skipped when the stack failed.
  - **evidence and report**: `runs/<id>/evidence/` (emptied when a verification starts)
    keeps copies of the dependency
    logs, the stack output and logs, the brief, the agent report, the test file, the
    runner log, its output (traces, screenshots, videos) and the app log;
    `runs/<id>/report.md` follows the QA harness's findings template (PRs, integration,
    stack, E2E verdict, evidence index, findings). The owner is notified through herdr.
    `--comment-prs` (off by default) posts a short summary on each PR with
    `gh pr comment`. The worktrees and `integ/*` branches are removed unless
    `--keep-integ`.
- `herdr-orq verify <run-id>` verifies an integrating run, or verifies a finished
  (`done` or `failed`) run again when every task has an open PR (after fixing a busy
  port or a flaky E2E run). It takes the same verification options as `run`.
- `herdr-orq show <run-id> [--json]` and `herdr-orq list` read runs; `show` prints
  each task's status, agent suffix, base and PR, the report's path once there is
  one, and the env files its last verification installed (paths only). `herdr-orq resume <run-id>` re-plans a run whose planning was interrupted or
  failed (on the backend it fell back to, if any), dispatches a planned, dispatching or
  waiting run and goes on to verify it (re-arming a task that was being armed is safe:
  herdr-flow's "already armed" refusal counts as armed), and verifies an integrating or
  verifying run.
- `herdr-orq report [run-id | --all | --last N] [--json] [--flows] [--with-reverts]` reads the run folders and never
  writes: final phase, wall and per-phase time, each task's result, plan failures, the
  Claude→pi fallback, rounds at a cap, verification attempts (first attempt vs E2E repair)
  and a merge conflict in the last `report.md`. With `--all` / `--last N` it adds rates and
  means. The journal records plan attempts (`plan_attempts`), each task's correction round
  (`task_round`), why integration failed (`integration_failed`), the E2E result per attempt
  (`e2e_result`) and each agent call with the tokens and cost the backend reported
  (`agent_call`); older journals fall back to inference, and whatever is still unknown prints
  as `n/d`, never a guess (herdr-flow's `wait --json` gives the round number but not why it
  was sent; neither recorded stream carries a cost today).
- `herdr-orq failures [--parent DIR] [--harness ID] [--json]` reads every run's
  `events.jsonl` and never writes: what failed, grouped by the harness id of the run's
  `agent_call` entries (`unknown` for journals written before that field; a run whose
  calls name two harnesses counts under both). Per harness: runs, tasks, and rates with
  honest denominators for planning failed (runs with a `planning_failed` event, of all
  runs), first review failed (tasks whose final `task_round` (else their highest) is above 0, i.e. a
  correction round was sent, of the tasks with `task_round` events), capped (a
  `task_status` change to `capped` or an `impossible` event, of the tasks the journal
  names) and verification failed (`verification` verdicts other than `passed`, of the
  finished attempts). Then one line per failure: run id, task (or `-`), kind and a
  locator (the `IMPOSSIBLE/<task>.md` path, the report path, the round, or the count of
  planning failures). `--harness ID` keeps one group (an id no run has prints an empty
  report and exits 0); `--json` prints the same data. Only identifiers, paths and counts
  are printed (no error, prompt or finding text), masked like the other reports. What the
  journal cannot tell is left out: why a review failed (herdr-flow keeps the findings in
  its inbox), and the first review of tasks on journals written before `task_round`
  (they are not in that denominator). An unreadable journal is listed by run id only.
- `herdr-orq drain-patterns [--flow KEY] [--flow-state-dir DIR] [--min N] [--json]` reads
  archived findings under every `<state_dir>/<flow>/archive/*/` batch (rounds, `reset-*`,
  late `issues`) and `archive/*.md`,
  and never writes: repeated findings are grouped by deterministic category (redundant
  comments, commented-out code, broad/swallowed exceptions, missing tests, typing issues,
  architecture/import coupling, and a normalized fallback key) and only patterns seen at
  least `--min` times (default 2) are printed, sorted by count then key. Each pattern
  carries a concrete deterministic check to promote it into (a lint rule such as ruff
  ERA001/BLE001 or a custom rule with a root-cause message, a pyright type check, an
  import-linter contract, or a regression test) instead of growing AGENTS.md or skills;
  text and samples are masked (`***`) like the other reports.
  Signal cleanup: placeholder-only bodies (a stray `$1`) and the notices the flow
  writes itself (precheck failures, the tests guard, the spec check) are ignored and
  counted as noise; patterns are grouped per repo (`repo@branch` belongs to `repo`)
  and each carries a stable `id`.
- `herdr-orq drain-patterns --pr-comments OWNER/REPO` (repeatable) also mines the review
  comments humans left on that repository's pull requests, read with
  `gh api --paginate repos/OWNER/REPO/pulls/comments` (GET only; bot comments skipped).
  Without `gh`, offline, not logged in, or for a repository not on GitHub, it prints a
  note and still mines the archived findings. Nothing is written to GitHub.
- `herdr-orq drain-patterns --promote ID [--target REF]` or `--dismiss ID` records the
  pattern in a local registry (`--registry FILE`, else `$HERDR_DRAIN_PATTERNS_REGISTRY`,
  else `drain-patterns-registry.json` next to the flow state root), so promoted or
  dismissed patterns stop resurfacing; `--include-resolved` shows them again. The
  registry is the only file this command writes: it never edits a target repository.
- `herdr-orq gate --baseline ID --candidate ID [--min-runs N] [--parent DIR] [--json]`
  decides from past runs whether a candidate harness may replace the baseline. It mines
  the same rates as `failures` for both ids and compares each one (lower is better): a
  rate is `improved`, `regressed`, `unchanged`, or `not_comparable` when either side
  counted nothing (`n/d`), which never decides. Verdict and exit code: `insufficient`
  (15) when either id has fewer than `--min-runs` runs (default 3), else `reject` (14)
  when any rate regressed, `no_improvement` (14) when none improved, and `promote` (0)
  when at least one improved and none regressed. Run the candidate first with
  `--harness DIR` (or `HERDR_HARNESS`) so its runs carry its id. Read-only: it never
  switches harness or writes anything, so promoting stays a human merge. Both ids must
  differ; an unreadable journal is listed by run id only. Like `failures`, a run whose
  agent calls name both ids counts for both, and `unknown` (pre-harness journals) is a
  valid id.
- `herdr-orq propose --out DIR [--harness DIR] [--parent DIR] [--model M] [--pi-model M]
  [--json]` writes a candidate harness for `gate` to judge. The source harness is
  selected like everywhere else (`--harness`, else `HERDR_HARNESS`, else the bundled
  one); its id picks its failures from the journals (the same mining as `failures`).
  Each failure kind that occurred selects the templates a proposal may rewrite:
  `planning_failed` -> `planning.plan`, `planning.repair`; `verification_failed` ->
  `verification.brief`, `verification.guard_rules`, `verification.e2e_agent`,
  `verification.e2e_repair`; `first_review_failed` and `capped` ->
  `flow.developer_contract`, `flow.findings`. Review gates and control signals
  (`flow.gate_*`, `flow.findings_approved`, `flow.findings_apply`, PR, stacked, commit
  message, delivery, onboarding and orchestrator texts, every `workspace.*`) are never
  rewritten. The planner's LLM (Claude, pi on a quota) gets the failure report
  (identifiers, paths, counts), the masked text of up to 5 `IMPOSSIBLE/<task>.md` files
  of capped tasks (2000 characters each, only from the parent's run folders) and each
  target template with its placeholders; the prompt that asks it lives in code, not in
  the harness. Its answer must be `{"templates": {...}, "rationale": "..."}` naming only
  target keys and keeping every placeholder; anything else is refused (exit 1, the key
  named, no text echoed) and nothing is written. The candidate is the source copied,
  the changed templates replaced and `version` bumped (`1` -> `2`, `1.4` -> `1.5`, else
  `.1` appended), built beside `--out` and moved there only once it loads. An existing
  `--out` is refused before the LLM is called. It prints the new id, the changed keys,
  the rationale and the next steps: `diff -r <source> <out>`, runs with
  `--harness <out>`, then `herdr-orq gate --baseline <old id> --candidate <new id>`
  (`--json` prints the same data). Exit codes: 0 written, 16 no failures for that
  harness (no LLM call), 1 usage or refused answer, 10 LLM failure. Nothing is promoted.
- `herdr-orq down <run-id> [--cancel] [--dry-run] [--wait SECONDS]` stops a whole
  orchestration, as `herdr-flow down` stops one flow. `run`, `resume` and `verify`
  record themselves in `runs/<id>/orq.pid` (pid + process start time, so a reused pid
  is never mistaken for them; a second process on the same run exits 6). `down` first
  sends that herdr-orq SIGINT and waits for it to exit (default 60s): it saves the run,
  stops the QA stack and removes the env files as on Ctrl-C. If it is still alive,
  nothing else is touched (exit 7). Then every armed task's flow gets `herdr-flow down
  --keep-state` and developing tasks go back to armed, so `herdr-orq resume` arms them
  again. `--cancel` resets the flows instead and ends the run as `cancelled` (also from
  `failed`; a `done` run keeps its phase). `--dry-run` prints the plan as JSON. A flow
  that fails to close is reported and exits 5; the others still close.

### Secrets during verification

Fresh integration worktrees lack the gitignored env files the stack needs. herdr-orq
copies only the files the parent allowlists in flow.json:

```json
"parents": {
  "acme": {
    "path": "/home/me/work/acme",
    "repos": ["acme-be", "acme-fe"],
    "verification": { "copy_files": ["Acme-be/.env", "Acme-fe/.env"] }
  }
}
```

- Paths are relative to the parent and must sit inside one of its registered backend or
  frontend repos; absolute paths, `..`, duplicates and any path with `prod` in a name
  (`.env.prod`, `prod/.env`, any case) are refused before anything runs. Without the
  key nothing is copied.
- Each file is copied to the same path in that repo's integration worktree with mode
  `0600`, never through a symlink (source or target) and never over an existing file.
  They exist only while the stack runs and the deterministic E2E run needs them: they
  are removed before the repair round and always at the end (also on a crash or
  Ctrl-C). Contents never appear in logs, errors or the report; `report.md` and
  `herdr-orq show` list the paths that were installed.
- Every value they hold (4 characters or more) is replaced by `***` in the failure
  output the agent gets, in every text file kept under `runs/<id>/evidence/` (images
  and videos are left as they are) and in `report.md`, PR comments and notifications.
  A key that names a secret (`PASSWORD`, `TOKEN`, `KEY`, `AUTH`, `SECRET`, `PIN`, `OTP`,
  `CODE`...) is masked whatever its value; other keys keep public literals readable
  (booleans, null words, environment names, loopback hosts, numbers of up to five
  digits), so JSON evidence stays parseable.
- The E2E agent never sees them: it runs under bubblewrap (`/usr/bin/bwrap`, required;
  missing or failing to start fails the step, there is no unsandboxed fallback) with
  every namespace but the network unshared, `/usr` and `/etc` read-only, a fresh
  `/proc`, `/dev` and `/tmp`, an empty tmpfs `$HOME`, a cleared environment (only
  `LANG`, `LC_*`, `TERM`, `TZ`, plus `PI_OFFLINE=1`), read-only pi's install and node,
  read-only an allowlist of `~/.pi/agent` (launcher, releases, packages, extensions,
  settings, model catalog, provider login; never sessions or MCP credentials), the
  front's integration worktree read-only and only its `tests/` folder writable (so not
  `node_modules`, configs, app code or the worktree's `.git` file). The owner's repos
  and the rest of `$HOME` are not visible. `HERDR_KIT_SANDBOX_IT=1 uv run pytest -k
  sandbox` proves the isolation with the real bwrap.
- Screenshots and videos may show values on screen.

### The test guard

The test the agent writes later runs on the host, unsandboxed, with the env files
present. So after every agent step (draft and repair), before any env file is
installed and before anything runs, herdr-orq checks it on the host:

1. **Scope** (git): compared with the integration commit, only
   `tests/<run slug>.e2e.ts` may be created or modified, as a regular, non-executable
   file of at most 64 KiB (not a symlink). Anything else (another test or helper,
   `package.json`, lock files, `e2e.config.ts`, app code, a deletion, a mode change,
   an ignored file under `tests/`, a moved `HEAD`) is a violation. git runs with hooks
   and fsmonitor off, only in a folder shaped `<parent>/.herdr/runs/<id>/integ/<repo>`
   whose `.git` file links back from its git dir.
2. **Content** (TypeScript AST, `e2e_test_guard.cjs` shipped with herdr-kit and run
   with `node` and the front worktree's own `typescript`): imports only from `e2e`,
   `@e2e-dev/*` and relative helpers inside `tests/`; no `import(...)`, `import.meta`
   or non-literal `require`; no `eval`, `Function`, `.constructor`, string timers; no
   `process`, `globalThis`, `global`, `Deno`, `Bun`, `module`, `__dirname`,
   `__filename`, `Buffer`; no `Reflect`, `Proxy`, `__proto__`, prototype or
   descriptor lookups; no member access with a non-literal key (`obj[key]`); no
   `fetch`, `XMLHttpRequest`, `WebSocket`, `EventSource`, `sendBeacon` (anywhere, also
   in browser callbacks); every URL in a string (also one assembled from literals or
   decoded from literal `atob`/`fromCharCode` arguments) must be relative or
   `http(s)://localhost|127.0.0.1[:port]`; no string literal over 2 KiB and no
   decoder (`atob`, `btoa`, `fromCharCode`, `fromCodePoint`, `unescape`, `decodeURI*`)
   on non-literal arguments; a file that does not parse is rejected.

Any finding, and any failure of the guard itself (no `node`, no `typescript` in the
worktree, a timeout, malformed output), rejects the test: the worktree is reset to the
integration commit (`reset --hard`, `clean` of untracked files and of ignored files
under `tests/`; dependencies stay), the verification fails with exit `13`, and nothing
else runs (no env files, no stack, no E2E run, no further repair round). `report.md`
gets a **Guard** section (each round's verdict, and rule, file, line and a shortened,
redacted snippet per finding) and a P1 finding; `herdr-orq show` prints
`guard: passed|rejected (...)`. The agent's prompts state these rules up front.

The guard is defense in depth, **not a sandbox**. Known bypass classes a static check
cannot close:

- strings assembled at runtime from variables, arrays, `split`/`reverse`/`join`,
  regex sources or numbers (URLs and code built that way are invisible to it);
- code evaluated in the browser from strings (`browser.evaluate('...')`) that builds
  its target the same way, and browser navigation or resources pointed at such URLs
  (the browser has network access);
- capabilities of the allowed packages themselves (`e2e`, `@e2e-dev/*`), for example
  an API that issues HTTP requests or reads files, and existing helpers under
  `tests/` that use Node APIs;
- reflection or global access the rules do not name (new runtime APIs);
- the app under test and its configuration, which run from the integration worktree
  by design.

The remaining protection against these is that the agent never sees env values and
the integration worktree is throwaway; a network allowlist for the host-side E2E run
would be the next layer.

Requires `PATH/.herdr/manifest.json` (run `herdr-init` first; herdr-orq never runs it).
Exit codes: `0` done, `1` usage/config error (missing manifest, bad ticket, unknown
run, no herdr workspace, a development repo without base branch, ambiguous QA client),
`7` dispatch timeout, `9` plan still invalid after the repair round, `10` LLM backend
failure, `11` a task was capped or failed, `13` verification failed (merge conflict, a
PR head that cannot be integrated, QA stack, test guard, E2E; see `report.md`), `14`/`15`
`gate` not promoted/insufficient runs, `16` `propose` found nothing to propose, `130` interrupted. After `7`, `9`, `10` or `130` the
run is kept and `herdr-orq resume <run-id>` continues it; after `11`, `herdr-orq resume
<run-id>` re-checks the capped/failed flows once a human decided on them; after `13`,
`herdr-orq verify <run-id>` verifies it again.

## Development

```sh
uv sync                         # environment (Python 3.14)
uv run ruff check .             # lint
uv run ruff format --check .    # formatting
uv run pyright                  # strict type check of src/
uv run lint-imports             # architecture contracts
uv run pytest -q                # tests (characterization runs against both implementations)
HERDR_FLOW_IMPL=package uv run pytest tests/characterization    # only the migrated entry point
HERDR_FLOW_IMPL=snapshot uv run pytest tests/characterization   # only legacy/herdr_flow.py
UPDATE_GOLDEN=1 uv run pytest tests/characterization   # rewrite golden files, then review the diff
uv run pytest tests/simulation tests/characterization tests/flow   # before releasing a change to the flow loop
```

`tests/simulation/` is the edge-case pack for the review/drain/delivery loop: stories over a
scripted world (`tests/simulation/world.py`: fake gates, fake `gh`, recording herdr, the real
watcher cycle and drain) for the round cap, a herdr failure in a drain, a silent or blocked
gate, a diff that changes mid-review, stacked and minor-findings deliveries, a PR without the
key or already merged, late findings, and `arm` without the card key. Run it before changing
the loop; a change that loosens the cap or accepts a merged PR as a delivery must break one.

The characterization suite never touches real state: it points `--config`, `--state-dir`,
`HOME` and the XDG dirs into a temp dir, and shadows `herdr`, `herdr-layout`, `gh`,
`systemd-run` and `systemctl` with a recording fake on `PATH`.

## Sources

- OpenTelemetry semantic conventions for generative AI: https://opentelemetry.io/docs/specs/semconv/gen-ai/
- OpenInference semantic conventions: https://arize-ai.github.io/openinference/spec/semantic_conventions.html
- Arize Phoenix: https://arize.com/docs/phoenix and its configuration (`PHOENIX_HOST`): https://arize.com/docs/phoenix/self-hosting/configuration
- OpenCode CLI: https://opencode.ai/docs/cli/
- The idea behind timing, outcome evals and traces (radar note): https://x.com/gregisenberg/status/2128546860163879229
## Optional: LangSmith (Observability & A/B Evals) and LangGraph Plan Engine

Both integrations are **opt-in** and live in optional dependency groups so the base install stays lightweight:

```bash
uv sync --group langsmith   # OTLP/HTTP trace export + A/B skill eval datasets/experiments
uv sync --group langgraph   # opt-in LangGraph engine + SQLite checkpointer for `herdr-orq plan`
```

### LangSmith tracing (live & batch) and A/B skill evals

Activation requires `LANGSMITH_API_KEY` in your environment (without it, every LangSmith hook is a silent no-op). Never put API keys in `flow.json`; secrets in span attributes and uploaded review cases are redacted before export.

- **Environment variables:** `LANGSMITH_API_KEY` (required), `LANGSMITH_PROJECT` (default `herdr-flow`), `LANGSMITH_ENDPOINT` (default `https://api.smith.langchain.com`), `LANGSMITH_TRACING=true|false`.
- **Optional `flow.json` defaults:** `defaults.langsmith: {"enabled": true, "project": "herdr-flow"}` (no `api_key` allowed).
- **Live export from `herdr-flow`:** when `LANGSMITH_API_KEY` is set and either `defaults.langsmith.enabled: true` or `LANGSMITH_TRACING=true`, every `herdr-flow` stage (`arm`, `precheck`, `gate`, `verdict`, `drain`, `delivery`) exports only new spans incrementally using a persisted `langsmith_cursor` and deterministic OTel trace/span IDs (best-effort with 2 s timeout; network errors log once to stderr and never block the flow).
- **Batch export of existing flow traces (OTel -> LangSmith OTLP/HTTP):**
  ```bash
  LANGSMITH_API_KEY=... herdr-orq traces --exporter langsmith --project herdr-flow
  ```
- **A/B evaluate a review `SKILL.md` change (baseline vs candidate):**
  ```bash
  LANGSMITH_API_KEY=... herdr-orq eval-skill-ab \
    --dataset evals/local/reviews.jsonl \
    --skills-dir ~/.agents/skills \
    --candidate-skills-dir /tmp/edited-skills \
    --skill review-correctness \
    --langsmith-dataset herdr-review-correctness-ab
  ```

### Opt-in LangGraph engine with persistent SQLite checkpoints for `herdr-orq plan`

Runs the planning loop (`invoke_agent -> validate_plan -> build_repair`) on a LangGraph `StateGraph` backed by `SqliteSaver` (`$XDG_STATE_HOME/herdr/plan-checkpoints.sqlite`, overridable via `--checkpoint-db` or `HERDR_PLAN_CHECKPOINT_DB`) while still calling the existing CLI runners (Claude CLI / `pi` fallback). Persisted state is JSON-safe and secret-redacted. If `LANGSMITH_API_KEY` is set, each run also emits redacted OTel spans to LangSmith.

```bash
# Run with persistent SQLite checkpoints (thread id derived stably from parent/ticket/task)
herdr-orq plan --engine langgraph "Add favorites endpoint and UI"

# Resume an interrupted plan from its last checkpoint without repeating completed nodes
herdr-orq plan --engine langgraph --resume "Add favorites endpoint and UI"

# List or prune persisted checkpoint threads
herdr-orq plan-threads
herdr-orq plan-threads --prune --keep 10
```
