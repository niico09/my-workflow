"""Gate briefs point reviewers at this diff's runtime verification summary and artifacts."""

from __future__ import annotations

import json
import sys
from typing import TYPE_CHECKING, Any

from support.prompt_golden import assert_prompt_golden
from support.sandbox import PACKAGE_COMMAND, Sandbox, default_config

from herdr_kit.adapters.fs_flow_state import FilesystemFlowState
from herdr_kit.cli import _legacy_flow as flow
from herdr_kit.cli.exit_codes import EXIT_OK

if TYPE_CHECKING:
    from pathlib import Path


def setup(tmp_path: Path, verify: dict[str, Any] | None) -> tuple[Sandbox, Path, Path, str]:
    box = Sandbox(tmp_path, PACKAGE_COMMAND)
    config = default_config(box.checkout)
    if verify is not None:
        config["repos"]["demo"]["verify"] = verify
    box.write_config(config)
    box.respond("herdr", ["agent", "prompt"])
    repo = box.git_repo()
    exclude = repo / ".git" / "info" / "exclude"
    exclude.write_text(exclude.read_text(encoding="utf-8") + ".herdr/verify/\n", encoding="utf-8")
    flow_dir = box.flow_dir("demo")
    flow_dir.mkdir(parents=True)
    (flow_dir / "cwd").write_text(f"{repo}\n", encoding="utf-8")
    return box, repo, flow_dir, flow.candidate_hash(str(repo))


def verify_writing(name: str) -> dict[str, Any]:
    script = (
        "import pathlib\n"
        f"path = pathlib.Path({name!r})\n"
        "path.parent.mkdir(parents=True, exist_ok=True)\n"
        "path.write_text('ok\\n')\n"
    )
    return {"cmd": [sys.executable, "-c", script], "artifacts_dir": ".herdr/verify"}


def prompted_briefs(box: Sandbox) -> list[str]:
    return [
        arg
        for call in box.calls("herdr")
        if call[:2] == ["agent", "prompt"]
        for arg in call[2:]
        if "[Herdr flow]" in arg
    ]


def test_review_briefs_include_the_summary_written_by_this_runs_verification(
    tmp_path: Path,
) -> None:
    box, _repo, flow_dir, diff_hash = setup(tmp_path, verify_writing(".herdr/verify/health.log"))

    proc = box.run("review", "demo")

    assert proc.returncode == EXIT_OK, proc.stderr
    briefs = prompted_briefs(box)
    assert len(briefs) == 2
    for brief in briefs:
        assert "## Runtime verification evidence" in brief
        assert str(flow_dir / f"verify_summary.{diff_hash}.json") in brief
        assert "- verify: ok" in brief
        assert "- `.herdr/verify/health.log`" in brief


def test_a_flow_without_verification_gets_the_unchanged_brief(tmp_path: Path) -> None:
    box, _repo, _flow_dir, _diff_hash = setup(tmp_path, None)

    proc = box.run("review", "demo")

    assert proc.returncode == EXIT_OK, proc.stderr
    briefs = prompted_briefs(box)
    assert len(briefs) == 2
    assert all("Runtime verification evidence" not in brief for brief in briefs)


def test_a_summary_of_another_diff_or_a_malformed_one_is_ignored(tmp_path: Path) -> None:
    box, _repo, flow_dir, diff_hash = setup(tmp_path, None)
    path = flow_dir / f"verify_summary.{diff_hash}.json"
    path.write_text(
        json.dumps({"diff_hash": "0000000000000000", "checks": [], "artifacts": []}),
        encoding="utf-8",
    )

    proc = box.run("review", "demo", "--dry-run")

    assert proc.returncode == EXIT_OK, proc.stderr
    assert "Runtime verification evidence" not in proc.stdout
    path.write_text("{not json", encoding="utf-8")
    proc = box.run("review", "demo", "--dry-run")
    assert "Runtime verification evidence" not in proc.stdout


def test_the_evidence_section_is_pinned_byte_for_byte(tmp_path: Path) -> None:
    state = FilesystemFlowState(tmp_path, "demo@feat/x")
    state.ensure()
    diff_hash = "0123456789abcdef"
    (state.root / f"verify_summary.{diff_hash}.json").write_text(
        json.dumps(
            {
                "diff_hash": diff_hash,
                "checks": [["lint", "ok"], ["verify", "warn (exit code 1)"]],
                "artifacts": [".herdr/verify/health.log", ".herdr/verify/home.png"],
                "feature_map": "feature-map.md",
            }
        ),
        encoding="utf-8",
    )
    repo = {"name": "demo@feat/x", "max_rounds": 2, "path": "/work/demo"}

    brief = flow.build_brief(
        repo, "review", 1, {"focus": "design"}, "/work/wt", diff_hash, state=state
    )

    assert_prompt_golden(
        "flow_gate_brief_verify_evidence.txt", brief.replace(str(tmp_path), "<state>")
    )
