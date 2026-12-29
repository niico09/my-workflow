---
name: empirical-research
description: Pre-plan research routine to run before writing code. Reads design principles and project goals, gathers evidence from code, evals and reports, and returns a go or drop verdict. Read-only.
---
# Empirical research

Objective: research before planning or writing code. Read-only: do not edit files, run
state-mutating commands, or commit.

1. **Read the target repository's rules**: `design-principles.md` and `project-goals.md`.
   If either is missing, say which one is missing and continue without inventing its
   content.
2. **Gather empirical evidence** from existing code, evals and reports. Cite `file:line`
   for code and reports, or the exact command and its observed result for read-only checks
   you run. Prefer existing evidence; run a bounded read-only check only when it resolves a
   named uncertainty.
3. **Output a concise verdict before any code is written**, with these parts:
   - **Aligns**: how the proposal fits the design principles and project goals, with
     evidence.
   - **Tensions**: where it conflicts with a principle or risks missing a measured goal,
     with evidence.
   - **Measurement plan**: which metric, threshold and verification command will prove the
     outcome; name gaps when a goal or command is missing.
   - **Go or drop**: one explicit recommendation (`go` or `drop`) with the shortest reason
     and, if applicable, the next check.

Keep the verdict short and evidence-dense. Do not propose code before the verdict.

## Sources

- <https://x.com/poteto/status/2137630422595231887>
- `skills/review-correctness/SKILL.md`
- `skills/review-design/SKILL.md`
- `herdr/docs/templates/design-principles.md`
- `herdr/docs/templates/project-goals.md`
