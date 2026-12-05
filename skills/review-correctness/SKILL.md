---
name: review-correctness
description: Pre-commit review of an uncommitted diff for correctness, security and tests. Read-only. Used by the herdr-flow qa gate.
---
# Review: correctness, security and tests

Goal: ONLY the uncommitted changes (`git diff --cached`, `git diff`, and untracked new files). Do not edit, do not stage, do not commit.

1. **Correctness**: inverted logic, off-by-one, null/undefined, swallowed errors, async without await, race conditions, broken API contracts or migrations, dates and time zones, i18n.
2. **Security** (apply `security-audit` as a guide, not as a full audit): authz/authn in what changed, unvalidated input, injection (SQL, shell, path), secrets in the diff, more permissive rules (Firestore/CORS), PII in logs.
3. **Tests**: every new or changed behavior has a test. Run the affected tests with the repo's command and cite the actual result (`verification-before-completion`). A failing test is a blocker. If a bug is not obvious, use `systematic-debugging` to give the root cause.

Severity: **blocker** (it breaks something or is unsafe) · **major** (likely bug, missing test for new behavior) · **minor**.
One post per finding, with file:line, evidence, and the minimal fix.
Verdict `--pass` only if there is no blocker and no major.
