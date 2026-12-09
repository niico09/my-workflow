"""The verification prompts, byte for byte (see support/prompt_golden.py)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from support.harness import builtin_harness
from support.planning_fixtures import plan, task
from support.prompt_golden import assert_prompt_golden

from herdr_kit.orchestration.domain.run import RunId, RunState
from herdr_kit.verification.application.prompts import (
    brief_prompt,
    e2e_agent_prompt,
    e2e_repair_prompt,
)

NOW = datetime(2026, 11, 27, 2, 15, 9, tzinfo=UTC)
STATE = RunState.start(RunId.new(NOW, "Agregar favoritos"), "/w", "Agregar favoritos", None, NOW)
TASKS = (
    task("api", "acme-be", branch="acme-1-api"),
    task("screen", "acme-fe", branch="acme-1-screen", depends_on=("api",)),
)
TEST = "tests/agregar-favoritos.e2e.ts"
COMMAND = "npx e2e run tests/agregar-favoritos.e2e.ts"


@pytest.mark.parametrize(
    ("contract", "qa", "name"),
    [
        ("POST /favorites -> 201", "Evidence first.", "full"),
        (None, None, "minimal"),
    ],
)
def test_brief_prompt(contract: str | None, qa: str | None, name: str) -> None:
    rendered = brief_prompt(plan(*TASKS, contract=contract), STATE, qa, builtin_harness())

    assert_prompt_golden(f"verification_brief_{name}.txt", rendered)


def test_e2e_agent_prompt() -> None:
    rendered = e2e_agent_prompt(
        "# Brief\nFavoritos\n", STATE, test_file=TEST, command=COMMAND, harness=builtin_harness()
    )

    assert_prompt_golden("verification_e2e_agent.txt", rendered)


def test_e2e_repair_prompt() -> None:
    rendered = e2e_repair_prompt(
        test_file=TEST, command=COMMAND, failure="  FAIL login\n", harness=builtin_harness()
    )

    assert_prompt_golden("verification_e2e_repair.txt", rendered)
