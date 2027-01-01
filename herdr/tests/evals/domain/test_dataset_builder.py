"""Unit tests for pure review-eval dataset builder domain helpers."""

from __future__ import annotations

from herdr_kit.evals.domain.dataset_builder import (
    BlameHit,
    MergedPR,
    assign_split,
    is_fix_or_revert_pr,
    is_noise_pr,
    is_touched_by_later_fix,
    make_case_id,
    parse_unified_diff_hunks,
    pick_introducing_commit,
    strip_lockfile_diffs,
)


def _pr(  # noqa: PLR0913
    number: int,
    title: str,
    *,
    body: str = "",
    labels: tuple[str, ...] = (),
    merged_at: str = "2026-12-01T10:00:00Z",
    author: str = "dev",
) -> MergedPR:
    return MergedPR(
        number=number,
        title=title,
        body=body,
        labels=labels,
        merge_commit=f"{number:040x}",
        merged_at=merged_at,
        author=author,
    )


def test_fix_revert_and_noise_classification() -> None:
    assert is_fix_or_revert_pr(_pr(1, "fix(loans): guard null amount")) == "fix"
    assert is_fix_or_revert_pr(_pr(2, "TL-47: fix: avoid false positive")) == "fix"
    assert is_fix_or_revert_pr(_pr(3, 'Revert "feat: new flow"')) == "revert"
    assert is_fix_or_revert_pr(_pr(4, "feat: add endpoint")) is None
    assert is_noise_pr(_pr(5, "chore(deps): bump next", labels=("dependencies",))) is True
    assert is_fix_or_revert_pr(_pr(6, "[DEPLOY TO PROD] release: dev -> main")) is None


def test_parse_unified_diff_hunks_pins_removed_lines_and_skips_new_files() -> None:
    diff = """diff --git a/src/new.py b/src/new.py
--- /dev/null
+++ b/src/new.py
@@ -0,0 +1,3 @@
+x = 1
diff --git a/src/calc.py b/src/calc.py
--- a/src/calc.py
+++ b/src/calc.py
@@ -10,5 +10,5 @@ def div(a, b):
     x = 1
-    return a / b
+    return a / b if b else 0
     y = 2
"""
    hunks = parse_unified_diff_hunks(diff)
    assert len(hunks) == 1
    assert hunks[0].file == "src/calc.py"
    assert hunks[0].blame_start == 11
    assert hunks[0].blame_end == 11


def test_pick_introducing_commit_handles_majority_and_ties() -> None:
    fix_sha = "f" * 40
    a = "a" * 40
    b = "b" * 40
    winner, reason = pick_introducing_commit(
        [BlameHit("f.py", 1, a), BlameHit("f.py", 2, a), BlameHit("f.py", 3, b)],
        fix_commit=fix_sha,
    )
    assert winner == a
    assert reason is None

    tie_sha, tie_reason = pick_introducing_commit(
        [BlameHit("f.py", 1, a), BlameHit("f.py", 2, b)],
        fix_commit=fix_sha,
    )
    assert tie_sha is None
    assert tie_reason == "ambiguous_blame"

    none_sha, none_reason = pick_introducing_commit([], fix_commit=fix_sha)
    assert none_sha is None
    assert none_reason == "no_blame_hits"


def test_assign_split_is_deterministic_and_make_case_id_is_valid() -> None:
    cid = make_case_id("Acme-SA/acme-loans-be", 530)
    assert cid == "acme-loans-be-pr-530"
    assert assign_split(cid, 0.2) == assign_split(cid, 0.2)
    assert assign_split(cid, 0.0) == "work"
    assert assign_split(cid, 1.0) == "holdout"


def test_is_touched_by_later_fix_respects_window() -> None:
    cand = _pr(10, "feat: add calc", merged_at="2026-11-01T00:00:00Z")
    fix_soon = _pr(11, "fix: calc", merged_at="2026-11-10T00:00:00Z")
    fix_late = _pr(12, "fix: calc", merged_at="2026-12-20T00:00:00Z")

    assert is_touched_by_later_fix(
        cand, frozenset({"src/calc.py"}), [(fix_soon, frozenset({"src/calc.py"}))], window_days=30
    )
    assert not is_touched_by_later_fix(
        cand, frozenset({"src/calc.py"}), [(fix_late, frozenset({"src/calc.py"}))], window_days=30
    )


def test_strip_lockfile_diffs_drops_lockfiles_and_keeps_code() -> None:
    raw = (
        "diff --git a/package-lock.json b/package-lock.json\n"
        "--- a/package-lock.json\n+++ b/package-lock.json\n@@ -1 +1 @@\n-old\n+new\n"
        "diff --git a/src/app.ts b/src/app.ts\n"
        "--- a/src/app.ts\n+++ b/src/app.ts\n@@ -1 +1 @@\n-a\n+b\n"
    )
    cleaned = strip_lockfile_diffs(raw)
    assert "package-lock.json" not in cleaned
    assert "src/app.ts" in cleaned
