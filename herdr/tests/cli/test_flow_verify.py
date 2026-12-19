"""Runtime verification integrates with prechecks, local artifacts and delivery prompts."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from typing import TYPE_CHECKING, Any, cast

import pytest
from support.sandbox import PACKAGE_COMMAND, Sandbox, default_config

from herdr_kit.cli import _legacy_flow as flow
from herdr_kit.cli.exit_codes import EXIT_GATE, EXIT_OK, EXIT_USAGE

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

SENSITIVE_VALUE = "super-secret-token"
resolve_flow = cast(
    "Callable[..., dict[str, Any]]",
    flow.resolve_flow,  # pyright: ignore[reportUnknownMemberType]
)
render_delivery_prompt = cast(
    "Callable[..., str]",
    flow.delivery_prompt,  # pyright: ignore[reportUnknownMemberType]
)
run_cycle = cast(
    "Callable[..., None]",
    flow.run_cycle,  # pyright: ignore[reportUnknownMemberType]
)


def sandbox_with_verify(
    tmp_path: Path,
    verify: dict[str, Any] | None,
    *,
    pre_review_checks: list[dict[str, Any]] | None = None,
) -> Sandbox:
    box = Sandbox(tmp_path, PACKAGE_COMMAND)
    config = default_config(box.checkout)
    entry = config["repos"]["demo"]
    entry["stack_threshold_lines"] = 0
    if verify is not None:
        entry["verify"] = verify
    if pre_review_checks is not None:
        entry["pre_review_checks"] = pre_review_checks
    box.write_config(config)
    return box


def passing_verify() -> dict[str, Any]:
    return {"cmd": [sys.executable, "-c", "print('runtime verification')"]}


def verify_writing(files: list[str], links: dict[str, str] | None = None) -> dict[str, Any]:
    """A verify command that writes ``files`` (and ``link -> target`` symlinks) under its cwd,
    the way a real run leaves its artifacts."""
    script = (
        "import pathlib, sys\n"
        f"for name in {files!r}:\n"
        "    path = pathlib.Path(name)\n"
        "    path.parent.mkdir(parents=True, exist_ok=True)\n"
        "    path.write_text(f'artifact {name}\\n')\n"
        f"for link, target in {(links or {})!r}.items():\n"
        "    pathlib.Path(link).symlink_to(target)\n"
    )
    return {"cmd": [sys.executable, "-c", script]}


def prepare_flow(box: Sandbox) -> tuple[Path, Path, str]:
    repo = box.git_repo()
    exclude = repo / ".git" / "info" / "exclude"
    exclude.write_text(exclude.read_text(encoding="utf-8") + ".herdr/verify/\n", encoding="utf-8")
    flow_dir = box.flow_dir("demo")
    flow_dir.mkdir(parents=True)
    (flow_dir / "cwd").write_text(f"{repo}\n", encoding="utf-8")
    return repo, flow_dir, flow.candidate_hash(str(repo))


def read_summary(flow_dir: Path, diff_hash: str) -> dict[str, Any]:
    return json.loads((flow_dir / f"verify_summary.{diff_hash}.json").read_text(encoding="utf-8"))


def delivery_prompt(
    box: Sandbox,
    diff_hash: str,
    monkeypatch: pytest.MonkeyPatch,
) -> str:
    def no_pr(_state: object, _repo: object) -> None:
        return None

    config: dict[str, Any] = json.loads(box.config_path.read_text(encoding="utf-8"))
    repo = resolve_flow(config, "demo")
    state = flow.RepoState(box.state_dir, "demo")
    monkeypatch.setattr(flow, "flow_pr", no_pr)
    return render_delivery_prompt(config, repo, state, diff_hash)


def test_precheck_runs_verify_after_existing_checks_and_collects_capped_artifacts(
    tmp_path: Path,
) -> None:
    outside = tmp_path / "outside.log"
    outside.write_text("not an artifact\n", encoding="utf-8")
    written = [
        f".herdr/verify/{'nested' if index % 2 else 'root'}/{index:02}.log" for index in range(52)
    ]
    box = sandbox_with_verify(
        tmp_path,
        verify_writing(written, {".herdr/verify/outside-link.log": str(outside)}),
        pre_review_checks=[{"name": "lint", "cmd": [sys.executable, "-c", "print('lint ok')"]}],
    )
    _repo, flow_dir, diff_hash = prepare_flow(box)
    expected = sorted(written)[:50]

    proc = box.run("precheck", "demo")

    assert proc.returncode == EXIT_OK, proc.stderr
    assert "lint: ok" in proc.stdout
    assert "verify: ok" in proc.stdout
    payload = read_summary(flow_dir, diff_hash)
    assert set(payload) == {"diff_hash", "checks", "artifacts", "feature_map"}
    assert payload["diff_hash"] == diff_hash
    assert payload["checks"] == [["lint", "ok"], ["verify", "ok"]]
    assert payload["feature_map"] == "feature-map.md"
    assert payload["artifacts"] == expected
    assert len(payload["artifacts"]) == 50
    assert ".herdr/verify/outside-link.log" not in payload["artifacts"]
    raw = (flow_dir / f"verify_summary.{diff_hash}.json").read_text(encoding="utf-8")
    assert raw == json.dumps(payload, separators=(",", ":"), sort_keys=True) + "\n"


@pytest.mark.parametrize("command", ["precheck", "review"])
def test_failed_verify_blocks_and_persists_its_status(tmp_path: Path, command: str) -> None:
    box = sandbox_with_verify(
        tmp_path,
        {"cmd": [sys.executable, "-c", "raise SystemExit(7)"]},
    )
    _repo, flow_dir, diff_hash = prepare_flow(box)

    proc = box.run(command, "demo")

    assert proc.returncode == EXIT_GATE
    if command == "precheck":
        assert "verify: fail" in proc.stdout
    else:
        assert "precheck failed" in proc.stderr
    assert read_summary(flow_dir, diff_hash)["checks"] == [["verify", "fail (exit code 7)"]]
    assert box.calls("herdr") == []


def test_summary_and_delivery_prompt_redact_environment_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    verify = verify_writing([f".herdr/verify/{SENSITIVE_VALUE}/screenshot.png"])
    verify["feature_map"] = f"feature-{SENSITIVE_VALUE}.md"
    box = sandbox_with_verify(tmp_path, verify)
    box.env["API_TOKEN"] = SENSITIVE_VALUE
    _repo, flow_dir, diff_hash = prepare_flow(box)

    proc = box.run("precheck", "demo")

    assert proc.returncode == EXIT_OK, proc.stderr
    raw = (flow_dir / f"verify_summary.{diff_hash}.json").read_text(encoding="utf-8")
    assert SENSITIVE_VALUE not in raw
    assert "***" in raw
    payload = json.loads(raw)
    assert payload["feature_map"] == "feature-***.md"
    assert payload["artifacts"] == [".herdr/verify/***/screenshot.png"]

    monkeypatch.setenv("API_TOKEN", SENSITIVE_VALUE)
    prompt = delivery_prompt(box, diff_hash, monkeypatch)
    assert "## Verification" in prompt
    assert "- verify: ok" in prompt
    assert "Feature map: `feature-***.md`" in prompt
    assert "- `.herdr/verify/***/screenshot.png`" in prompt
    assert "outside git" in prompt
    assert SENSITIVE_VALUE not in prompt


def test_precheck_dry_run_lists_verify_without_running_or_writing_summary(
    tmp_path: Path,
) -> None:
    marker = tmp_path / "verify-ran"
    box = sandbox_with_verify(
        tmp_path,
        {"cmd": [sys.executable, "-c", f"open({str(marker)!r}, 'w').write('ran')"]},
    )
    _repo, flow_dir, _diff_hash = prepare_flow(box)

    proc = box.run("precheck", "demo", "--dry-run")

    assert proc.returncode == EXIT_OK, proc.stderr
    assert "verify (required, generic, timeout 300s)" in proc.stdout
    assert not marker.exists()
    assert not list(flow_dir.glob("verify_summary.*.json"))


def test_repo_without_verify_is_unchanged_and_malformed_summary_is_ignored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    box = sandbox_with_verify(tmp_path, None)
    _repo, flow_dir, diff_hash = prepare_flow(box)

    proc = box.run("precheck", "demo")

    assert proc.returncode == EXIT_OK
    assert "no pre_review_checks configured" in proc.stdout
    assert not list(flow_dir.glob("verify_summary.*.json"))
    baseline = delivery_prompt(box, diff_hash, monkeypatch)
    assert "## Verification" not in baseline

    (flow_dir / f"verify_summary.{diff_hash}.json").write_text(
        '{"diff_hash": 42, "checks": "invalid"}', encoding="utf-8"
    )
    assert delivery_prompt(box, diff_hash, monkeypatch) == baseline


def test_invalid_verify_config_is_a_usage_error(tmp_path: Path) -> None:
    box = sandbox_with_verify(tmp_path, {"cmd": []})

    proc = box.run("precheck", "demo")

    assert proc.returncode == EXIT_USAGE
    assert "verify: 'cmd' must be a non-empty command" in proc.stderr


def test_run_cycle_runs_verify_and_persists_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    box = sandbox_with_verify(tmp_path, passing_verify())
    repo_path, flow_dir, diff_hash = prepare_flow(box)
    config: dict[str, Any] = json.loads(box.config_path.read_text(encoding="utf-8"))
    repo = resolve_flow(config, "demo")
    state = flow.RepoState(box.state_dir, "demo")
    state.ensure()
    prompted: list[str] = []

    def fake_build_brief(*_args: object, **_kwargs: object) -> str:
        return "brief"

    def fake_agent_status(_name: str) -> str:
        return "idle"

    def fake_drain(_args: argparse.Namespace) -> int:
        return EXIT_OK

    def ignore(_text: str) -> None:
        return None

    def fake_prompt_gates(
        _repo: dict[str, Any], briefs: list[tuple[str, str]], **_kwargs: object
    ) -> list[tuple[str, str]]:
        prompted.extend(role for role, _brief in briefs)
        return []

    monkeypatch.setattr(flow, "build_brief", fake_build_brief)
    monkeypatch.setattr(flow, "prompt_gates", fake_prompt_gates)
    monkeypatch.setattr(flow, "_agent_status", fake_agent_status)
    monkeypatch.setattr(flow, "cmd_drain", fake_drain)
    args = argparse.Namespace(
        config=str(box.config_path), state_dir=str(box.state_dir), repo="demo"
    )

    run_cycle(
        args,
        repo,
        state,
        list(repo["gates"]),
        {},
        str(repo_path),
        diff_hash,
        ignore,
        ignore,
    )

    assert prompted == ["qa", "review"]
    assert read_summary(flow_dir, diff_hash)["checks"] == [["verify", "ok"]]


def test_warn_verify_failure_is_nonblocking_and_recorded(tmp_path: Path) -> None:
    box = sandbox_with_verify(
        tmp_path,
        {"cmd": [sys.executable, "-c", "raise SystemExit(7)"], "mode": "warn"},
    )
    _repo, flow_dir, diff_hash = prepare_flow(box)

    proc = box.run("precheck", "demo")

    assert proc.returncode == EXIT_OK, proc.stderr
    assert "verify: warn" in proc.stdout
    assert read_summary(flow_dir, diff_hash)["checks"] == [["verify", "warn (exit code 7)"]]
    assert (flow_dir / "inbox" / f"warn-precheck-{diff_hash}.md").exists()


def test_verify_failure_output_is_redacted_in_finding(tmp_path: Path) -> None:
    box = sandbox_with_verify(
        tmp_path,
        {
            "cmd": [
                sys.executable,
                "-c",
                f"print({SENSITIVE_VALUE!r}); raise SystemExit(7)",
            ]
        },
    )
    box.env["API_TOKEN"] = SENSITIVE_VALUE
    _repo, flow_dir, diff_hash = prepare_flow(box)

    proc = box.run("precheck", "demo")

    assert proc.returncode == EXIT_GATE
    finding = (flow_dir / "inbox" / f"precheck-{diff_hash}.md").read_text(encoding="utf-8")
    assert SENSITIVE_VALUE not in finding
    assert "***" in finding


def test_summary_redacts_values_of_the_repo_env_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database_url = "db-user:pw@db.example/app"
    verify = verify_writing([f".herdr/verify/{database_url}/screenshot.png"])
    verify["feature_map"] = f"feature-{database_url}.md"
    box = sandbox_with_verify(tmp_path, verify)
    repo, flow_dir, diff_hash = prepare_flow(box)
    exclude = repo / ".git" / "info" / "exclude"
    exclude.write_text(exclude.read_text(encoding="utf-8") + ".env\n", encoding="utf-8")
    (repo / ".env").write_text(f"DATABASE_URL={database_url}\n", encoding="utf-8")

    proc = box.run("precheck", "demo")

    assert proc.returncode == EXIT_OK, proc.stderr
    raw = (flow_dir / f"verify_summary.{diff_hash}.json").read_text(encoding="utf-8")
    assert database_url not in raw
    assert database_url not in delivery_prompt(box, diff_hash, monkeypatch)


def test_ordinary_environment_values_are_not_masked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    box = sandbox_with_verify(
        tmp_path,
        {
            "cmd": [
                sys.executable,
                "-c",
                "print('got less than 3 unless retried'); raise SystemExit(7)",
            ]
        },
    )
    box.env["TERM_PROGRAM"] = "herdr"
    box.env["PAGER"] = "less"
    _repo, flow_dir, diff_hash = prepare_flow(box)

    proc = box.run("precheck", "demo")

    assert proc.returncode == EXIT_GATE
    finding = (flow_dir / "inbox" / f"precheck-{diff_hash}.md").read_text(encoding="utf-8")
    assert "got less than 3 unless retried" in finding
    assert "***" not in finding

    verify_box = sandbox_with_verify(tmp_path / "ok", verify_writing([".herdr/verify/health.json"]))
    verify_box.env["TERM_PROGRAM"] = "herdr"
    _repo, verify_dir, verify_hash = prepare_flow(verify_box)
    assert verify_box.run("precheck", "demo").returncode == EXIT_OK
    assert read_summary(verify_dir, verify_hash)["artifacts"] == [".herdr/verify/health.json"]
    monkeypatch.setenv("TERM_PROGRAM", "herdr")
    assert "- `.herdr/verify/health.json`" in delivery_prompt(verify_box, verify_hash, monkeypatch)


def test_mismatched_diff_hash_summary_is_ignored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    box = sandbox_with_verify(tmp_path, None)
    _repo, flow_dir, diff_hash = prepare_flow(box)
    (flow_dir / f"verify_summary.{diff_hash}.json").write_text(
        json.dumps(
            {
                "diff_hash": "different-diff",
                "checks": [["verify", "ok"]],
                "artifacts": [],
                "feature_map": "feature-map.md",
            }
        ),
        encoding="utf-8",
    )

    assert "## Verification" not in delivery_prompt(box, diff_hash, monkeypatch)


def test_summary_lists_only_artifacts_this_verify_run_wrote(tmp_path: Path) -> None:
    write_health = (
        "import pathlib\n"
        "path = pathlib.Path('.herdr/verify/health.json')\n"
        "path.parent.mkdir(parents=True, exist_ok=True)\n"
        "path.write_text('{}')\n"
    )
    box = sandbox_with_verify(tmp_path, {"cmd": [sys.executable, "-c", write_health]})
    repo, flow_dir, diff_hash = prepare_flow(box)
    stale = repo / ".herdr" / "verify" / "login-fail.png"
    stale.parent.mkdir(parents=True)
    stale.write_bytes(b"png")
    an_hour_ago = time.time() - 3600
    os.utime(stale, (an_hour_ago, an_hour_ago))

    proc = box.run("precheck", "demo")

    assert proc.returncode == EXIT_OK, proc.stderr
    assert read_summary(flow_dir, diff_hash)["artifacts"] == [".herdr/verify/health.json"]
    assert stale.exists()
