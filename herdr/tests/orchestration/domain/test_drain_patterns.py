"""Repeated drain findings grouped deterministically with promotion suggestions."""

from __future__ import annotations

import json
from typing import cast

import pytest

from herdr_kit.orchestration.domain.drain_patterns import (
    ArchivedFinding,
    DrainPattern,
    DrainPatternsReport,
    PatternSuggestion,
    mine_drain_patterns,
    parse_archived_finding,
)


def finding(
    text: str,
    *,
    flow: str = "demo@feat-a",
    filename: str = "review-20260101T000000-0001.md",
    severity: str = "major",
) -> ArchivedFinding:
    return ArchivedFinding(flow, "round-1", filename, "review", severity, text)


def test_groups_by_category_and_sorts_by_count_then_key() -> None:
    findings = [
        finding("Unused variable foo in bar.py:12", flow="flow-a@one", filename="review-1.md"),
        finding("redundant comment: restates the code", flow="flow-a@two", filename="qa-1.md"),
        finding("Unused variable foo in bar.py:99", flow="flow-a@two", filename="review-2.md"),
        finding("Obvious comment adds no value", flow="flow-a@one", filename="review-3.md"),
    ]

    report = mine_drain_patterns(findings)

    assert report.total_findings == 4
    assert report.min_count == 2
    assert [(p.category, p.count) for p in report.patterns] == [
        ("redundant-comment", 2),
        ("other", 2),
    ]
    redundant, other = report.patterns
    assert redundant.key == "redundant-comment"
    assert redundant.flows == ("flow-a@one", "flow-a@two")
    assert redundant.severities == ("major",)
    assert "comment" in redundant.sample
    assert other.key == "unused variable foo in bar py line"
    assert other.flows == ("flow-a@one", "flow-a@two")


def test_threshold_drops_patterns_below_min_count() -> None:
    findings = [
        finding("Missing test for the retry branch"),
        finding("Missing test for the retry branch"),
        finding("Broad exception: except Exception: pass"),
    ]

    assert [p.category for p in mine_drain_patterns(findings, min_count=2).patterns] == [
        "missing-tests"
    ]
    assert [p.category for p in mine_drain_patterns(findings, min_count=1).patterns] == [
        "missing-tests",
        "broad-exception",
    ]
    assert mine_drain_patterns(findings, min_count=3).patterns == ()


def test_invalid_min_count_is_rejected() -> None:
    with pytest.raises(ValueError, match="at least 1"):
        mine_drain_patterns([], min_count=0)


@pytest.mark.parametrize(
    ("text", "category", "kind"),
    [
        ("# increment counter increments the loop index", "redundant-comment", "lint"),
        ("Remove commented-out code: # return value", "commented-out-code", "lint"),
        ("Broad exception handler: except Exception: pass", "broad-exception", "lint"),
        ("Swallowed exception: except: pass", "broad-exception", "lint"),
        ("Missing test for the retry branch", "missing-tests", "regression-test"),
        ("Missing type annotation on helper", "typing", "types"),
        (
            "Domain imports adapter module (import coupling)",
            "architecture-coupling",
            "import-contract",
        ),
        ("Use pathlib instead of os.path", "other", "regression-test"),
    ],
)
def test_classifies_anti_slop_and_other_findings_with_a_concrete_suggestion(
    text: str, category: str, kind: str
) -> None:
    report = mine_drain_patterns([finding(text), finding(text)])

    [pattern] = report.patterns
    assert pattern.category == category
    assert pattern.suggestion.kind == kind
    assert pattern.suggestion.rule_hint
    assert pattern.suggestion.rationale
    assert pattern.suggestion.kind in {"lint", "types", "import-contract", "regression-test"}


def test_fallback_normalizes_case_punctuation_whitespace_and_line_numbers() -> None:
    findings = [
        finding("Prefer pathlib over os.path in helpers.py:12"),
        finding("prefer  pathlib over os.path in helpers.py:45!"),
    ]

    [pattern] = mine_drain_patterns(findings).patterns

    assert pattern.category == "other"
    assert pattern.key == pattern.key.lower()
    assert pattern.key == "prefer pathlib over os path in helpers py line"
    assert pattern.count == 2


def test_secrets_are_masked_in_samples_and_documents() -> None:
    token = "sk-" + "a" * 24
    gh_token = "ghp_" + "b" * 30
    findings = [
        finding(f"Missing test for API_KEY={token} and {gh_token}"),
        finding(f"Missing test for {gh_token} and API_KEY={token}"),
    ]

    report = mine_drain_patterns(findings)
    document = report.to_document()
    dumped = json.dumps(document)

    assert token not in dumped
    assert gh_token not in dumped
    assert "***" in dumped
    assert report.patterns[0].suggestion.kind == "regression-test"
    assert report.patterns[0].sample.count("***") >= 1


def test_report_document_carries_the_report_and_suggestion_fields() -> None:
    report = mine_drain_patterns([finding("Missing test"), finding("Missing test")])

    document = report.to_document()

    assert document["total_findings"] == 2
    assert document["min_count"] == 2
    patterns = cast("list[dict[str, object]]", document["patterns"])
    first = patterns[0]
    assert first["category"] == "missing-tests"
    assert first["key"] == "missing-tests"
    assert first["count"] == 2
    assert first["flows"] == ["demo@feat-a"]
    assert first["severities"] == ["major"]
    assert first["sample"] == "Missing test"
    assert set(cast("dict[str, object]", first["suggestion"])) == {
        "kind",
        "rule_hint",
        "rationale",
    }


def test_direct_pattern_masks_its_sample() -> None:
    pattern = DrainPattern(
        category="other",
        key="key",
        count=2,
        flows=("a",),
        severities=("major",),
        sample="leaked API_TOKEN=hunter2",
        suggestion=PatternSuggestion("lint", "rule", "why"),
    )

    assert "hunter2" not in pattern.sample
    assert "***" in pattern.sample
    document = DrainPatternsReport(2, 2, (pattern,)).to_document()
    patterns = cast("list[dict[str, object]]", document["patterns"])
    assert patterns[0]["sample"] == pattern.sample


def test_parse_archived_finding_reads_header_role_and_severity() -> None:
    content = (
        "<!-- herdr-flow role=review diff=abcdef1234567890 -->\n"
        "major: Missing type annotation on helper\n"
    )

    parsed = parse_archived_finding(
        "demo@feat-a", "round-1", "review-20260101T000000-0001.md", content
    )

    assert parsed.flow == "demo@feat-a"
    assert parsed.round_name == "round-1"
    assert parsed.role == "review"
    assert parsed.severity == "major"
    assert "Missing type annotation" in parsed.text
    assert "herdr-flow" not in parsed.text


def test_parse_archived_finding_falls_back_to_filename_role_and_unknown_severity() -> None:
    parsed = parse_archived_finding("flow", "archive", "qa-20260101T000000-0001.md", "just text")

    assert parsed.role == "qa"
    assert parsed.severity == "unknown"
