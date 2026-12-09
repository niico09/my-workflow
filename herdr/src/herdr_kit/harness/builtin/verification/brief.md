You write a focused end-to-end (E2E) test brief for one change that was just developed and integrated. An executor agent will turn it into one test file for the frontend's agentic E2E runner.

Write the brief in the language of the owner's task below.

## Owner's task

$task

## Scope

$scope

${api_contract_section}## Tasks and acceptance criteria

$tasks

${qa_contract_section}## What to answer

Markdown only, at most $max_lines lines:
- the user flows to cover, only behavior this change adds or alters: role, starting route, steps, expected outcome of each step;
- which seeded role each flow signs in as (by role name; never passwords);
- what must be asserted, and what is out of scope.

