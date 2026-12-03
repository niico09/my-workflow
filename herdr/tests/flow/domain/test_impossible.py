"""IMPOSSIBLE.md content: metadata and names only, secrets masked (pure domain)."""

from __future__ import annotations

import pytest

from herdr_kit.flow.domain.impossible import CapReport, mask_secrets, render_impossible

REPORT = CapReport(
    key="demo@acme-45-login",
    repo="demo",
    round=2,
    max_rounds=2,
    at="2026-12-03T01:30:00-03:00",
    diff_hash="ad82d5d8350d161e",
    verdicts=(("qa", "pass"), ("review", "fail")),
    pending=("review-20261203T013000-0001.md",),
    task_path="/state/demo@acme-45-login/task.md",
    inbox="/state/demo@acme-45-login/inbox",
    archive="/state/demo@acme-45-login/archive",
    watch_log="/state/demo@acme-45-login/watch.log",
)


def test_it_names_the_task_the_check_that_failed_and_where_to_look() -> None:
    text = render_impossible(REPORT)

    assert text.startswith("# IMPOSSIBLE: demo@acme-45-login no cerró en 2/2 rondas")
    assert "/state/demo@acme-45-login/task.md" in text
    assert "ad82d5d8350d161e" in text
    assert "  - qa: pass" in text
    assert "  - review: fail" in text
    assert "  - review-20261203T013000-0001.md" in text
    assert "/state/demo@acme-45-login/inbox" in text
    assert "herdr-flow reset demo@acme-45-login" in text


def test_a_flow_without_brief_gates_or_diff_still_renders() -> None:
    bare = CapReport(
        key="demo",
        repo="demo",
        round=1,
        max_rounds=1,
        at="t",
        diff_hash=None,
        verdicts=(),
        pending=(),
        task_path=None,
        inbox="i",
        archive="a",
        watch_log="w",
    )

    text = render_impossible(bare)

    assert "sin --task-file" in text
    assert "ninguno procesado" in text
    assert "(el repo no tiene gates)" in text
    assert "(ninguno)" in text


def test_the_rendered_file_never_carries_a_credential_that_slipped_into_a_field() -> None:
    leaky = CapReport(
        key="demo@acme-45-login",
        repo="demo",
        round=2,
        max_rounds=2,
        at="t",
        diff_hash=None,
        verdicts=(),
        pending=("qa-API_TOKEN=abc123def456.md",),
        task_path="/s/task.md",
        inbox="/s/inbox?token=ghp_" + "a" * 30,
        archive="a",
        watch_log="w",
    )

    text = render_impossible(leaky)

    assert "abc123def456" not in text
    assert "ghp_" not in text
    assert "***" in text


@pytest.mark.parametrize(
    ("raw", "gone"),
    [
        ("DATABASE_PASSWORD=hunter2 next", "hunter2"),
        ("api_key: s3cr3tvalue", "s3cr3tvalue"),
        ("pushed with ghp_" + "b" * 36, "b" * 36),
        ("sk-" + "c" * 24, "c" * 24),
        ("AK" + "IA" + "ABCDEFGHIJKLMNOP", "ABCDEFGHIJKLMNOP"),
        ("-----BEGIN PRIVATE KEY-----\nMIIEvQ\n-----END PRIVATE KEY-----", "MIIEvQ"),
        ("blob " + "Ab1" * 14, "Ab1" * 14),
        ("secret " + "Ab1/" * 10, "Ab1/Ab1/Ab1"),
    ],
)
def test_mask_secrets_hides_credential_shapes(raw: str, gone: str) -> None:
    masked = mask_secrets(raw)

    assert gone not in masked
    assert "***" in masked


@pytest.mark.parametrize(
    "plain",
    [
        "demo@acme-45-login",
        "a-very-long-descriptive-branch-name-with-many-words-in-it",
        "ad82d5d8350d161e",
        "https://example.invalid/pr/45",
        "review-20261203T013000-0001.md",
        "/home/user1/projects/herdr/flow/demo/inbox",
    ],
)
def test_mask_secrets_leaves_ordinary_identifiers_alone(plain: str) -> None:
    assert mask_secrets(plain) == plain


def test_mask_secrets_masks_only_the_opaque_segment_of_a_path() -> None:
    assert mask_secrets("/srv/flows/" + "Ab1" * 14 + "/inbox") == "/srv/flows/***/inbox"
