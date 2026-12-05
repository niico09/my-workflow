---
name: review-design
description: Pre-commit review of an uncommitted diff for design and simplicity (SOLID, DRY, KISS, YAGNI, readability, blast radius). Read-only. Used by the herdr-flow review gate.
---
# Review: design and simplicity

Goal: ONLY the uncommitted changes (staged + unstaged + new files). Do not edit anything.

- **SOLID**: mixed responsibilities, modules that depend on concrete details, fat interfaces, inheritance instead of composition without a reason.
- **DRY**: duplicated logic that already exists in the repo. Search for it with `rg` or ast-grep before claiming it.
- **KISS / YAGNI**: abstractions, flags, parameters, or layers without a real second use; dead or speculative code.
- **Readability**: names, long functions, deep nesting, comments that restate the code.
- **Blast radius**: for each exported symbol that changed, list its callers (LSP/`rg`) and mark those that break or change behavior without a test.
- **Consistency** with the repo's conventions; do not impose personal taste.

Only actionable findings, with file:line and the smallest change that fixes them.
Severity: **major** (complexity or coupling that will be expensive later) · **minor** (style or readability).
Verdict `--pass` if there is no major.
