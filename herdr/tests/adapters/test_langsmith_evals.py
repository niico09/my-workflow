"""LangSmith experiment tracker: mocked client, secret redaction, no-op without key."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from herdr_kit.adapters.langsmith_evals import LangSmithExperimentTracker
from herdr_kit.evals.domain.judge import QUESTIONS, JudgeVerdict
from herdr_kit.evals.domain.review_case import (
    Label,
    RecordedReview,
    ReviewCase,
    ReviewInput,
)
from herdr_kit.evals.domain.scoring import CaseResult, EvalReport


@dataclass
class _FakeExample:
    inputs: dict[str, Any]
    outputs: dict[str, Any]


@dataclass
class _FakeExpResult:
    experiment_name: str


@dataclass
class _FakeLangSmithClient:
    datasets: set[str] = field(default_factory=set)
    examples: dict[str, list[_FakeExample]] = field(default_factory=dict)
    evaluations: list[dict[str, Any]] = field(default_factory=list)

    def has_dataset(self, *, dataset_name: str) -> bool:
        return dataset_name in self.datasets

    def create_dataset(self, dataset_name: str, *, description: str | None = None) -> None:
        self.datasets.add(dataset_name)
        self.examples.setdefault(dataset_name, [])

    def read_dataset(self, *, dataset_name: str) -> dict[str, str]:
        return {"name": dataset_name}

    def list_examples(self, *, dataset_name: str) -> list[_FakeExample]:
        return list(self.examples.get(dataset_name, []))

    def create_examples(
        self,
        *,
        inputs: list[dict[str, Any]],
        outputs: list[dict[str, Any]],
        dataset_name: str,
    ) -> None:
        bucket = self.examples.setdefault(dataset_name, [])
        for inp, out in zip(inputs, outputs, strict=True):
            bucket.append(_FakeExample(inputs=inp, outputs=out))

    def evaluate(
        self,
        target: Any,
        /,
        *,
        data: str,
        evaluators: list[Any],
        experiment_prefix: str,
        metadata: dict[str, Any] | None = None,
    ) -> _FakeExpResult:
        scored: list[list[dict[str, Any]]] = []
        for ex in self.examples.get(data, []):
            out = target(ex.inputs)
            scored.append([ev(ex.inputs, out, ex.outputs) for ev in evaluators])
        self.evaluations.append(
            {
                "data": data,
                "prefix": experiment_prefix,
                "metadata": metadata,
                "scored": scored,
            }
        )
        return _FakeExpResult(experiment_name=f"{experiment_prefix}-001")


def _sample_report(leaked_val: str) -> EvalReport:
    case = ReviewCase(
        schema_version=1,
        source="synthetic",
        id="case-1",
        role="review",
        skill="review-correctness",
        split="work",
        input=ReviewInput(diff_stat="1 file", diff_excerpt=f"+KEY = {leaked_val}"),
        review=RecordedReview(verdict="pass", findings=(f"found {leaked_val}",)),
        label=Label(verdict="pass", why=f"checked {leaked_val}", label_status="confirmed"),
    )
    verdict = JudgeVerdict(
        answers={q.id: "pass" for q in QUESTIONS},
        duration_ms=5,
    )
    return EvalReport(
        judge="fake",
        model="fake-m",
        split="work",
        runs_per_case=1,
        questions=QUESTIONS,
        results=(CaseResult(case, (verdict,)),),
    )


def test_noop_without_api_key() -> None:
    client = _FakeLangSmithClient()
    tracker = LangSmithExperimentTracker({}, client=client)  # type: ignore[arg-type]

    summary = tracker.record_experiment(
        dataset_name="herdr-review-ab",
        experiment_prefix="herdr-review-ab-baseline",
        variant="baseline",
        report=_sample_report("plain"),
    )

    assert summary is None
    assert not client.datasets
    assert not client.evaluations


def test_uploads_redacted_dataset_and_runs_evaluate() -> None:
    gh_val = "ghp_super_secret_review_diff_token_99"
    api_val = "lsv2_pt_test_langsmith_key_12345"
    client = _FakeLangSmithClient()
    tracker = LangSmithExperimentTracker(
        {"LANGSMITH_API_KEY": api_val, "GITHUB_TOKEN": gh_val},
        client=client,  # type: ignore[arg-type]
    )

    summary = tracker.record_experiment(
        dataset_name="herdr-review-ab",
        experiment_prefix="herdr-review-ab-candidate",
        variant="candidate",
        report=_sample_report(gh_val),
    )

    assert summary is not None
    assert summary.dataset_name == "herdr-review-ab"
    assert summary.experiment_name == "herdr-review-ab-candidate-001"
    assert summary.examples == 1
    assert "herdr-review-ab" in client.datasets
    ex = client.examples["herdr-review-ab"][0]
    assert gh_val not in ex.inputs["diff_excerpt"]
    assert gh_val not in ex.inputs["findings"][0]
    assert gh_val not in ex.outputs["why"]
    assert len(client.evaluations) == 1
    scores = {item["key"]: item["score"] for item in client.evaluations[0]["scored"][0]}
    assert scores == {"judge_passed": 1.0, "agreed_with_label": 1.0}
