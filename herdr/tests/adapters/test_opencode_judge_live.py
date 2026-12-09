"""One real judge run on a public fixture. Opt in with ``pytest -m live``: it calls a model."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from herdr_kit.adapters.opencode_judge import OpenCodeJudge
from herdr_kit.adapters.review_case_file import JsonlCaseStore
from herdr_kit.evals.domain.judge import QUESTION_IDS, QUESTIONS

FIXTURES = Path(__file__).parents[2] / "evals" / "fixtures" / "reviews.jsonl"


@pytest.mark.live
@pytest.mark.skipif(shutil.which("opencode") is None, reason="opencode is not installed")
def test_opencode_answers_every_question() -> None:
    case = JsonlCaseStore(FIXTURES).load()[0]
    verdict = OpenCodeJudge(timeout_seconds=240).judge(case, None, QUESTIONS)
    assert set(verdict.answers) == QUESTION_IDS
    assert verdict.duration_ms > 0
