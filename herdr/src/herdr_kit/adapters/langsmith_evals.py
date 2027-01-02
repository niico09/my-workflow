"""Optional LangSmith dataset & A/B experiment adapter for review-skill evals.

Uses the ``langsmith`` Python SDK (optional ``langsmith`` dependency group) lazily so the
core package and CLI run without it. Without ``LANGSMITH_API_KEY`` (or when tracing is
disabled), :class:`LangSmithExperimentTracker` is a silent no-op.

All uploaded diffs, findings, and labels pass through
:mod:`herdr_kit.verification.domain.secrets` before leaving the machine.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol, cast

from herdr_kit.adapters.langsmith_traces import (
    collect_secret_values,
    resolve_langsmith_settings,
)
from herdr_kit.evals.application.ports import ExperimentRunSummary
from herdr_kit.evals.domain.root_cause_scoring import score_case_root_causes
from herdr_kit.verification.domain.secrets import redact

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence

    from herdr_kit.evals.domain.review_case import ReviewCase
    from herdr_kit.evals.domain.scoring import CaseResult, EvalReport
    from herdr_kit.flow.domain.config import FlowConfig, LangSmithConfig


class LangSmithUnavailableError(RuntimeError):
    """The ``langsmith`` package is not installed in this environment."""


class _LangSmithClient(Protocol):
    """Minimal subset of ``langsmith.Client`` used by this adapter (easy to mock)."""

    def has_dataset(self, *, dataset_name: str) -> bool: ...

    def create_dataset(self, dataset_name: str, *, description: str | None = None) -> object: ...

    def read_dataset(self, *, dataset_name: str) -> object: ...

    def list_examples(self, *, dataset_name: str) -> Iterable[object]: ...

    def create_examples(
        self,
        *,
        inputs: Sequence[Mapping[str, object]],
        outputs: Sequence[Mapping[str, object]],
        dataset_name: str,
    ) -> object: ...

    def evaluate(
        self,
        target: Callable[[dict[str, object]], dict[str, object]],
        /,
        *,
        data: str,
        evaluators: Sequence[Callable[..., object]],
        experiment_prefix: str,
        metadata: dict[str, object] | None = None,
    ) -> object: ...


def _redact_case_inputs(case: ReviewCase, secrets: frozenset[str]) -> dict[str, object]:
    def clean(text: str) -> str:
        return redact(text, secrets) if secrets else text

    return {
        "case_id": case.id,
        "role": case.role,
        "skill": case.skill,
        "diff_stat": clean(case.input.diff_stat),
        "diff_excerpt": clean(case.input.diff_excerpt),
        "findings": [clean(item) for item in case.review.findings],
        "recorded_verdict": case.review.verdict,
    }


def _redact_case_reference(case: ReviewCase, secrets: frozenset[str]) -> dict[str, object]:
    def clean(text: str) -> str:
        return redact(text, secrets) if secrets else text

    return {
        "expected_verdict": case.label.verdict,
        "label_status": case.label.label_status,
        "recorded_matches_label": case.recorded_matches_label,
        "why": clean(case.label.why),
        "is_clean_pr": case.label.verdict == "pass" and not case.root_causes,
        "root_causes": [
            {
                "id": rc.id,
                "summary": clean(rc.summary),
                "spans": [
                    {"file": s.file, "start_line": s.start_line, "end_line": s.end_line}
                    for s in rc.spans
                ],
            }
            for rc in case.root_causes
        ],
    }


def _result_output(result: CaseResult, secrets: frozenset[str] = frozenset()) -> dict[str, object]:
    rc = score_case_root_causes(result)
    live_findings: list[str] = []
    for run in result.runs:
        for item in run.findings:
            clean_item = redact(item, secrets) if secrets else item
            if clean_item not in live_findings:
                live_findings.append(clean_item)
    errored = bool(result.errors) and not result.runs
    timed_out = errored and any(
        "timed out" in e.lower() or "timeout" in e.lower() for e in result.errors
    )
    return {
        "case_id": result.case.id,
        "majority_passed": result.majority_passed,
        "consistent": result.consistent,
        "runs": len(result.runs),
        "errors": len(result.errors),
        "question_majority": {
            q_id: result.majority_answer(q_id)
            for q_id in sorted({k for r in result.runs for k in r.answers})
        },
        "root_cause_matched": len(rc.matched_root_cause_ids),
        "root_cause_total": rc.total_root_causes,
        "fp_groups": len(rc.false_positive_groups),
        "is_clean_pr": rc.is_clean_pr,
        "diagnosis_correct": rc.diagnosis_correct,
        "suggested_fix_valid": rc.suggested_fix_valid,
        "live_verdict": result.majority_live_verdict,
        "live_findings": live_findings,
        "errored": errored,
        "timed_out": timed_out,
    }


def _eval_judge_passed(
    inputs: dict[str, object],
    outputs: dict[str, object],
    reference_outputs: dict[str, object],
) -> dict[str, object]:
    _ = inputs, reference_outputs
    passed = outputs.get("majority_passed")
    return {"key": "judge_passed", "score": 1.0 if passed is True else 0.0}


def _eval_agreed_with_label(
    inputs: dict[str, object],
    outputs: dict[str, object],
    reference_outputs: dict[str, object],
) -> dict[str, object]:
    _ = inputs
    passed = outputs.get("majority_passed")
    expected_match = reference_outputs.get("recorded_matches_label")
    if passed is None or expected_match is None:
        return {"key": "agreed_with_label", "score": 0.0}
    return {"key": "agreed_with_label", "score": 1.0 if passed == expected_match else 0.0}


def _eval_root_cause_recall(
    inputs: dict[str, object],
    outputs: dict[str, object],
    reference_outputs: dict[str, object],
) -> dict[str, object]:
    _ = inputs, reference_outputs
    matched = outputs.get("root_cause_matched")
    total = outputs.get("root_cause_total")
    if not isinstance(matched, int) or not isinstance(total, int) or total == 0:
        return {"key": "root_cause_recall", "score": None}
    return {"key": "root_cause_recall", "score": round(matched / total, 4)}


def _eval_root_cause_precision(
    inputs: dict[str, object],
    outputs: dict[str, object],
    reference_outputs: dict[str, object],
) -> dict[str, object]:
    _ = inputs, reference_outputs
    matched = outputs.get("root_cause_matched")
    fp = outputs.get("fp_groups")
    if not isinstance(matched, int) or not isinstance(fp, int) or (matched + fp) == 0:
        return {"key": "root_cause_precision", "score": None}
    return {"key": "root_cause_precision", "score": round(matched / (matched + fp), 4)}


def _eval_clean_pr_fp(
    inputs: dict[str, object],
    outputs: dict[str, object],
    reference_outputs: dict[str, object],
) -> dict[str, object]:
    _ = inputs, reference_outputs
    if outputs.get("is_clean_pr") is not True:
        return {"key": "clean_pr_fp_groups", "score": None}
    fp = outputs.get("fp_groups")
    return {"key": "clean_pr_fp_groups", "score": float(fp) if isinstance(fp, int) else 0.0}


def _eval_diagnosis_correct(
    inputs: dict[str, object],
    outputs: dict[str, object],
    reference_outputs: dict[str, object],
) -> dict[str, object]:
    _ = inputs, reference_outputs
    val = outputs.get("diagnosis_correct")
    if not isinstance(val, bool):
        return {"key": "diagnosis_correct", "score": None}
    return {"key": "diagnosis_correct", "score": 1.0 if val else 0.0}


def _eval_live_verdict_accuracy(
    inputs: dict[str, object],
    outputs: dict[str, object],
    reference_outputs: dict[str, object],
) -> dict[str, object]:
    _ = inputs
    if outputs.get("errored") is True:
        return {"key": "live_verdict_accuracy", "score": None}
    live = outputs.get("live_verdict")
    expected = reference_outputs.get("expected_verdict")
    if live is None or expected is None:
        return {"key": "live_verdict_accuracy", "score": None}
    return {"key": "live_verdict_accuracy", "score": 1.0 if live == expected else 0.0}


def _eval_suggested_fix_valid(
    inputs: dict[str, object],
    outputs: dict[str, object],
    reference_outputs: dict[str, object],
) -> dict[str, object]:
    _ = inputs, reference_outputs
    val = outputs.get("suggested_fix_valid")
    if not isinstance(val, bool):
        return {"key": "suggested_fix_valid", "score": None}
    return {"key": "suggested_fix_valid", "score": 1.0 if val else 0.0}


class LangSmithExperimentTracker:
    """Uploads review cases to a LangSmith dataset and records A/B eval experiments."""

    def __init__(
        self,
        environ: Mapping[str, str],
        *,
        config: FlowConfig | LangSmithConfig | None = None,
        client: _LangSmithClient | None = None,
        extra_secrets: Iterable[str] = (),
    ) -> None:
        self._environ = environ
        self._config = config
        self._injected_client = client
        self._extra_secrets = tuple(extra_secrets)

    def _build_client(self) -> tuple[_LangSmithClient, str] | None:
        settings = resolve_langsmith_settings(self._environ, self._config)
        if settings is None:
            return None
        if self._injected_client is not None:
            return self._injected_client, settings.project
        try:
            from langsmith import Client  # noqa: PLC0415 (optional dependency)
        except ImportError as exc:
            raise LangSmithUnavailableError(
                "langsmith is not installed: run `uv sync --group langsmith`"
            ) from exc
        client = Client(
            api_key=settings.api_key,
            api_url=settings.endpoint,
            workspace_id=settings.workspace_id,
        )
        return cast("_LangSmithClient", client), settings.project

    def record_experiment(
        self,
        *,
        dataset_name: str,
        experiment_prefix: str,
        variant: str,
        report: EvalReport,
        metadata: Mapping[str, object] | None = None,
    ) -> ExperimentRunSummary | None:
        built = self._build_client()
        if built is None:
            return None
        client, project = built
        secrets = collect_secret_values(self._environ, self._extra_secrets)

        if not client.has_dataset(dataset_name=dataset_name):
            client.create_dataset(
                dataset_name,
                description="herdr-kit review skill evaluation dataset (redacted)",
            )

        existing = list(client.list_examples(dataset_name=dataset_name))
        existing_ids: set[str] = set()
        for ex in existing:
            raw_inputs = getattr(ex, "inputs", None)
            if isinstance(raw_inputs, dict):
                case_id_val = cast("dict[str, object]", raw_inputs).get("case_id")
                if isinstance(case_id_val, str):
                    existing_ids.add(case_id_val)
        new_cases = [res.case for res in report.results if res.case.id not in existing_ids]
        if new_cases:
            client.create_examples(
                inputs=[_redact_case_inputs(c, secrets) for c in new_cases],
                outputs=[_redact_case_reference(c, secrets) for c in new_cases],
                dataset_name=dataset_name,
            )

        by_id = {res.case.id: _result_output(res, secrets) for res in report.results}

        def target(inputs: dict[str, object]) -> dict[str, object]:
            case_id = str(inputs.get("case_id", ""))
            return by_id.get(case_id, {"case_id": case_id, "majority_passed": None})

        rc_metrics = report.root_cause_metrics
        exp_metadata: dict[str, object] = {
            "herdr_variant": variant,
            "herdr_project": project,
            "judge": report.judge,
            "model": report.model,
            "split": report.split,
            "runs_per_case": report.runs_per_case,
            "root_cause_recall": rc_metrics.recall.rate,
            "root_cause_precision": rc_metrics.precision.rate,
            "fp_per_clean_pr": rc_metrics.fp_per_clean_pr,
            "diagnosis_correct": rc_metrics.diagnosis_correct.rate,
            "suggested_fix_valid": rc_metrics.suggested_fix_valid.rate,
            "live_verdict_accuracy": report.live_verdict_accuracy.rate,
            "errored_cases": report.errored_cases,
            "timed_out_cases": report.timed_out_cases,
            **(dict(metadata) if metadata else {}),
        }
        evaluators: list[Callable[..., object]] = [_eval_judge_passed, _eval_agreed_with_label]
        has_rc_dataset = any(
            res.case.root_causes or "clean-pr" in res.case.tags for res in report.results
        )
        if report.live_verdict_accuracy.of:
            evaluators.append(_eval_live_verdict_accuracy)
        if has_rc_dataset:
            evaluators.extend(
                [_eval_root_cause_recall, _eval_root_cause_precision, _eval_clean_pr_fp]
            )
        if rc_metrics.diagnosis_correct.of or rc_metrics.suggested_fix_valid.of:
            evaluators.extend([_eval_diagnosis_correct, _eval_suggested_fix_valid])
        exp_results = client.evaluate(
            target,
            data=dataset_name,
            evaluators=evaluators,
            experiment_prefix=experiment_prefix,
            metadata=exp_metadata,
        )
        exp_name = getattr(exp_results, "experiment_name", None) or experiment_prefix
        return ExperimentRunSummary(
            dataset_name=dataset_name,
            experiment_name=str(exp_name),
            variant=variant,
            examples=len(report.results),
        )
