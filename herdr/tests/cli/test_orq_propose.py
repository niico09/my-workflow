"""``herdr-orq propose`` on run folders written the way herdr-orq writes them."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from support.harness import builtin_harness
from support.orchestration_fakes import ScriptedRunners
from support.run_journals import SECRET, call, read_only_deps, write_run

from herdr_kit.adapters.fs_harness import load_harness, selected_harness_dir
from herdr_kit.adapters.fs_run_store import FilesystemRunStore
from herdr_kit.cli.exit_codes import EXIT_AGENT, EXIT_NOTHING_TO_PROPOSE, EXIT_OK, EXIT_USAGE
from herdr_kit.cli.orq import main
from herdr_kit.orchestration.domain.journal import JournalEntry
from herdr_kit.shared.ports.agent_runner import AgentRunnerError

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

    from herdr_kit.orchestration.domain.run import RunId

GUARD = "verification.guard_rules"
NEW_RULE = "\nNever delete a failing assertion."
RATIONALE = "verification kept failing on weakened tests"


def source_id() -> str:
    return str(builtin_harness().id)


def answer(templates: dict[str, str] | None = None, rationale: str = RATIONALE) -> str:
    chosen = templates or {GUARD: builtin_harness().template(GUARD).text + NEW_RULE}
    return json.dumps({"templates": chosen, "rationale": rationale})


def append(parent: Path, run_id: RunId, kind: str, detail: dict[str, str]) -> None:
    entry = JournalEntry("2026-12-09T10:05:00+00:00", kind, detail)
    FilesystemRunStore(parent).append_event(run_id, entry)


def failing_parent(parent: Path, impossible_text: str = "") -> Path:
    """One run of the bundled harness: a failed verification and a capped task."""
    run_id = write_run(parent, "fix", 0, call(source_id()))
    text = impossible_text or f"stuck: {SECRET}"
    path = FilesystemRunStore(parent).write_impossible(run_id, "t1", text)
    append(parent, run_id, "impossible", {"task": "t1", "path": path})
    append(parent, run_id, "verification", {"verdict": "failed", "report": "/x/report.md"})
    return parent


def propose(parent: Path, runners: ScriptedRunners, *argv: str) -> int:
    return main(["propose", "--parent", str(parent), *argv], read_only_deps(runners))


def tree(root: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file() and "__pycache__" not in path.parts
    }


def test_propose_writes_a_candidate_with_the_changed_templates_and_a_new_version(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    parent = failing_parent(tmp_path / "parent")
    out = tmp_path / "candidate"
    runners = ScriptedRunners(claude=[answer()])

    assert propose(parent, runners, "--out", str(out)) == EXIT_OK

    candidate = load_harness(out)
    assert (candidate.id.name, candidate.id.version) == ("herdr", "2")
    assert candidate.render(GUARD, test_file="t.spec.ts").endswith(NEW_RULE.strip())
    with selected_harness_dir(None, {}) as source:
        before, after = tree(source), tree(out)
    assert before.keys() == after.keys()
    assert sorted(k for k in before if before[k] != after[k]) == [
        "harness.toml",
        "verification/guard_rules.md",
    ]
    printed = capsys.readouterr()
    assert printed.err == ""
    lines = printed.out
    assert f"herdr-orq propose: wrote {candidate.id} to {out}" in lines
    assert f"from: {source_id()}" in lines
    assert f"changed: {GUARD}" in lines
    assert f"rationale: {RATIONALE}" in lines
    assert f"diff -r {source} {out}" in lines
    assert f"--harness {out}" in lines
    assert f"herdr-orq gate --baseline {source_id()} --candidate {candidate.id}" in lines


def test_the_prompt_carries_the_masked_truncated_impossible_text(tmp_path: Path) -> None:
    parent = failing_parent(tmp_path / "parent", f"stuck: {SECRET} " + "z" * 5000)
    runners = ScriptedRunners(claude=[answer()])

    assert propose(parent, runners, "--out", str(tmp_path / "out")) == EXIT_OK

    prompt = runners.primary.requests[0].prompt
    assert "stuck: " in prompt
    assert SECRET not in prompt
    assert "z" * 1900 in prompt
    assert "z" * 2001 not in prompt
    assert "Template flow.gate_brief" not in prompt


def test_an_impossible_path_outside_the_runs_is_not_read(tmp_path: Path) -> None:
    parent = tmp_path / "parent"
    run_id = write_run(parent, "fix", 0, call(source_id()))
    outside = tmp_path / "elsewhere" / "IMPOSSIBLE" / "t1.md"
    outside.parent.mkdir(parents=True)
    outside.write_text("PRIVATE NOTES", encoding="utf-8")
    append(parent, run_id, "impossible", {"task": "t1", "path": str(outside)})
    findings = builtin_harness().template("flow.findings").text + NEW_RULE
    runners = ScriptedRunners(claude=[answer({"flow.findings": findings})])

    assert propose(parent, runners, "--out", str(tmp_path / "out")) == EXIT_OK

    prompt = runners.primary.requests[0].prompt
    assert str(outside) in prompt
    assert "PRIVATE NOTES" not in prompt


def test_propose_json_prints_the_same_data(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    parent = failing_parent(tmp_path / "parent")
    out = tmp_path / "candidate"

    assert propose(parent, ScriptedRunners(claude=[answer()]), "--out", str(out), "--json") == 0

    document = json.loads(capsys.readouterr().out)
    candidate = str(load_harness(out).id)
    with selected_harness_dir(None, {}) as source:
        assert document == {
            "harness": candidate,
            "source": source_id(),
            "source_dir": str(source),
            "out": str(out),
            "changed": [GUARD],
            "rationale": RATIONALE,
            "next": [
                f"diff -r {source} {out}",
                f'herdr-orq run "<task>" --harness {out}',
                f"herdr-orq gate --baseline {source_id()} --candidate {candidate}",
            ],
        }


def test_an_existing_out_is_refused_before_the_llm(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    parent = failing_parent(tmp_path / "parent")
    out = tmp_path / "candidate"
    out.mkdir()
    runners = ScriptedRunners(claude=[answer()])

    assert propose(parent, runners, "--out", str(out)) == EXIT_USAGE

    assert "already exists" in capsys.readouterr().err
    assert runners.primary.requests == []
    assert list(out.iterdir()) == []


def test_no_failures_is_nothing_to_propose_without_an_llm_call(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    parent = tmp_path / "parent"
    write_run(parent, "ok", 0, call(source_id()))
    write_run(parent, "other", 1, call("other@1+cccc"), ("planning_failed", {}))
    runners = ScriptedRunners()
    out = tmp_path / "candidate"

    assert propose(parent, runners, "--out", str(out)) == EXIT_NOTHING_TO_PROPOSE

    assert "nothing to propose" in capsys.readouterr().err
    assert runners.primary.requests == []
    assert not out.exists()


def test_invalid_answers_are_usage_errors_and_write_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    parent = failing_parent(tmp_path / "parent")
    out = tmp_path / "candidate"
    bad = [
        ("no JSON here, HIDDEN", "not JSON"),
        (answer({"flow.gate_brief": "HIDDEN"}), "flow.gate_brief"),
        (answer({GUARD: "HIDDEN $nope"}), GUARD),
    ]

    for text, message in bad:
        assert propose(parent, ScriptedRunners(claude=[text]), "--out", str(out)) == EXIT_USAGE
        err = capsys.readouterr().err
        assert message in err
        assert "HIDDEN" not in err
        assert not out.exists()
    assert [p.name for p in tmp_path.iterdir()] == ["parent"]


def test_an_llm_failure_exits_with_the_agent_code(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    parent = failing_parent(tmp_path / "parent")
    runners = ScriptedRunners(claude=[AgentRunnerError("claude: overloaded")])

    assert propose(parent, runners, "--out", str(tmp_path / "out")) == EXIT_AGENT

    assert "claude: overloaded" in capsys.readouterr().err
    assert not (tmp_path / "out").exists()
