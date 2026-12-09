"""Every prompt herdr-init sends, byte for byte (see support/prompt_golden.py)."""

from __future__ import annotations

import pytest
from support.harness import builtin_harness
from support.prompt_golden import assert_prompt_golden
from support.workspace_fakes import FakeRunner, node_repo
from test_init_workspace import PARENT, World

from herdr_kit.workspace.application.init_workspace import InitWorkspace, WorkspacePorts
from herdr_kit.workspace.application.llm_steps import LlmSteps

SEPARATOR = "\n===== next prompt =====\n"


@pytest.mark.parametrize(("path_denies", "name"), [(True, "tools"), (False, "bundle")])
def test_every_init_prompt(path_denies: bool, name: str) -> None:
    runner = FakeRunner(path_denies=path_denies)
    world = World(runner=runner)
    world.scanner.repos["tools"] = node_repo("README.md", deps=("lodash",))  # refined
    ports = WorkspacePorts(world.scanner, world.docs, world.store, world.scanner)

    InitWorkspace(PARENT, ports, world.clock, LlmSteps(runner, builtin_harness())).run()

    prompts = SEPARATOR.join(request.prompt for request in runner.requests)
    assert_prompt_golden(f"workspace_init_{name}.txt", prompts)
