# Project Goals

Use this template to state measurable success at the project level and for each
subsystem. Every goal names a metric, a threshold that means it is met, and the command
that verifies it. Pair these goals with the trade-offs recorded in `design-principles.md`.
Keep goals outcome-focused; implementation steps belong in the task or plan, and
operational rules belong in `AGENTS.md`.

## Project goal

- **Goal:** `<desired outcome for the project>`
- **Metric:** `<quantity observed>`
- **Threshold:** `<value that means the goal is met>`
- **Verification command:** `<command that measures the metric and exits 0 when met>`
- **Baseline:** `<current value, date or commit>`
- **Owner:** `<person or role accountable for the goal>`

## Subsystem goal: `<subsystem name>`

- **Goal:** `<desired outcome for this subsystem>`
- **Metric:** `<quantity observed for the subsystem>`
- **Threshold:** `<value that means the goal is met>`
- **Verification command:** `<command targeting the subsystem that exits 0 when met>`
- **Baseline:** `<current value, date or commit>`
- **Owner:** `<person or role accountable for the goal>`

Repeat the subsystem goal section for every subsystem with a goal. Prefer commands
already wired into CI or `pre_review_checks`; when a metric has no verification command,
add the command before treating the goal as measurable.

## Sources

- <https://x.com/poteto/status/2137630422595231887>
- `AGENTS.md`
- `herdr/docs/templates/design-principles.md`
- `herdr/docs/templates/feature-map.md`
