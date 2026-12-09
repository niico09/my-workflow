"""herdr-orq eval-reviews and label-reviews --note, end to end on a cases file."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from review_case_builder import make_case

from herdr_kit.cli.exit_codes import EXIT_OK, EXIT_USAGE
from herdr_kit.cli.orq import main
from herdr_kit.evals.domain.judge import QUESTIONS, JudgeVerdict

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    import pytest

    from herdr_kit.evals.domain.judge import JudgeQuestion
    from herdr_kit.evals.domain.review_case import ReviewCase


def dataset(tmp_path: Path) -> Path:
    path = tmp_path / "cases.jsonl"
    cases = [make_case("a"), make_case("b", gate="fail"), make_case("h", split="holdout")]
    path.write_text("".join(c.model_dump_json() + "\n" for c in cases))
    return path


def test_labels_only_report(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["eval-reviews", "--dataset", str(dataset(tmp_path))])
    out = capsys.readouterr().out
    assert code == EXIT_OK
    assert "cases=2" in out
    assert "agreement            1/2 (50%)" in out
    assert "judge: none" in out


def test_judged_report_is_written(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    class Judge:
        name = "fake"
        model = "m"

        def judge(
            self, case: ReviewCase, skill: str | None, questions: Sequence[JudgeQuestion]
        ) -> JudgeVerdict:
            return JudgeVerdict({q.id: "pass" for q in questions}, duration_ms=1500)

    monkeypatch.setattr("herdr_kit.cli.orq_evals._judge", lambda _args: Judge())
    args = ["eval-reviews", "--dataset", str(dataset(tmp_path)), "--judge", "opencode"]
    code = main([*args, "--runs", "2", "--limit", "1", "--out", str(tmp_path / "runs"), "--json"])
    document = json.loads(capsys.readouterr().out)
    assert code == EXIT_OK
    assert document["cases"] == 1
    assert document["judge_runs"] == {"count": 2, "of": 2, "rate": 1.0}
    assert document["mean_duration_ms"] == 1500
    (written,) = (tmp_path / "runs").iterdir()
    assert json.loads(written.read_text())["judge"] == "fake"


def test_note_feeds_calibration_and_is_validated(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = dataset(tmp_path)
    qid = QUESTIONS[0].id
    note = ["label-reviews", "--dataset", str(path), "--case", "a", "--verdict", "fail"]
    assert main([*note, "--note", f"{qid}=fail"]) == EXIT_OK
    saved = json.loads(path.read_text().splitlines()[0])
    assert saved["label"]["notes"] == {qid: "fail"}
    assert saved["label"]["label_status"] == "confirmed"
    assert main([*note, "--note", "made-up=fail"]) == EXIT_USAGE
    assert "bad --note" in capsys.readouterr().err
