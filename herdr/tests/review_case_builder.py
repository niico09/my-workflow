"""Builders shared by the eval tests."""

from __future__ import annotations

import json
from typing import Any

from herdr_kit.evals.domain.review_case import ReviewCase, parse_cases


def make_case(  # noqa: PLR0913 (a test builder: every field has a default)
    case_id: str = "c1",
    *,
    gate: str = "pass",
    label: str = "fail",
    status: str = "provisional",
    split: str = "work",
    reverted: bool | None = None,
    notes: dict[str, str] | None = None,
    findings: list[str] | None = None,
) -> ReviewCase:
    document: dict[str, Any] = {
        "schema_version": 1,
        "id": case_id,
        "role": "qa",
        "skill": "review-correctness",
        "source": "synthetic",
        "split": split,
        "reverted": reverted,
        "input": {"diff_stat": " a.py | 1 +", "diff_excerpt": "+x = 1"},
        "review": {"verdict": gate, "findings": findings or []},
        "label": {
            "verdict": label,
            "why": "w",
            "label_status": status,
            "notes": notes or {},
        },
    }
    return parse_cases(json.dumps(document))[0]
