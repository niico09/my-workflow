"""The argparse surface of herdr-flow: subcommands, their options and usage errors."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from conftest import Sandbox

SUBCOMMAND_OPTIONS: dict[str, list[str]] = {
    "post": ["repo", "role", "-m", "--message", "--diff"],
    "status": ["repo"],
    "drain": ["repo", "--dry-run"],
    "reset": ["repo"],
    "purge": ["repo", "--all", "--yes", "--dry-run"],
    "down": ["repo", "--dry-run", "--keep-state"],
    "arm": ["name", "--dry-run", "--workspace-id", "--cwd", "--trust-repository", "--base"],
    "brief": ["name"],
    "review": ["repo", "--role", "--dry-run", "--serial"],
    "verdict": ["repo", "role", "diff_hash", "--pass", "--fail"],
    "gate": ["repo", "--cwd"],
    "watch": ["repo"],
}


def test_top_level_help_lists_every_subcommand_and_global_option(sandbox: Sandbox) -> None:
    proc = sandbox.run("--help", global_opts=False)

    assert proc.returncode == 0
    assert proc.stdout.startswith("usage: herdr-flow")
    assert "Deterministic findings relay with a hard round cap." in proc.stdout
    assert "--config" in proc.stdout
    assert "default ~/.config/herdr/flow.json" in proc.stdout
    assert "--state-dir" in proc.stdout
    for name in SUBCOMMAND_OPTIONS:
        assert name in proc.stdout


@pytest.mark.parametrize(("command", "options"), SUBCOMMAND_OPTIONS.items())
def test_subcommand_help_lists_its_options(
    sandbox: Sandbox, command: str, options: list[str]
) -> None:
    proc = sandbox.run(command, "--help", global_opts=False)

    assert proc.returncode == 0
    assert proc.stdout.startswith(f"usage: herdr-flow {command}")
    for option in options:
        assert option in proc.stdout


def test_missing_subcommand_is_an_argparse_error(sandbox: Sandbox) -> None:
    proc = sandbox.run(global_opts=False)

    assert proc.returncode == 2
    assert "the following arguments are required: command" in proc.stderr


def test_verdict_requires_pass_or_fail(sandbox: Sandbox) -> None:
    proc = sandbox.run("verdict", "demo", "qa", "0" * 16)

    assert proc.returncode == 2
    assert "one of the arguments --pass --fail is required" in proc.stderr


def test_missing_config_is_a_usage_error(sandbox: Sandbox) -> None:
    sandbox.config_path.unlink()

    proc = sandbox.run("status")

    assert proc.returncode == 1
    assert proc.stderr == f"herdr-flow: config not found: {sandbox.config_path}\n"


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("{not json", "invalid JSON"),
        ("[]", "expected a JSON object"),
        ('{"repos": {}}', "expected a non-empty 'repos' object"),
    ],
)
def test_malformed_config_is_a_usage_error(sandbox: Sandbox, content: str, message: str) -> None:
    sandbox.config_path.write_text(content, encoding="utf-8")

    proc = sandbox.run("status")

    assert proc.returncode == 1
    assert message in proc.stderr
