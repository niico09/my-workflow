"""Offline tests for the deterministic test-integrity check (JS/TS + Python)."""

from __future__ import annotations

import json
import subprocess
from typing import TYPE_CHECKING

import pytest

from herdr_kit.cli._legacy_flow import main as flow_main
from herdr_kit.flow.domain.errors import ConfigError
from herdr_kit.flow.domain.test_integrity import (
    analyze_test_integrity_diff,
    integrity_check_as_precheck,
    parse_test_integrity_severity,
    render_test_integrity_report,
)

if TYPE_CHECKING:
    from pathlib import Path


def test_detects_deleted_test_file_and_removed_test_block() -> None:
    diff = """\
diff --git a/tests/test_billing.py b/tests/test_billing.py
deleted file mode 100644
--- a/tests/test_billing.py
+++ /dev/null
@@ -1,3 +0,0 @@
-def test_charge():
-    assert charge(10) == 10
diff --git a/src/billing.test.ts b/src/billing.test.ts
--- a/src/billing.test.ts
+++ b/src/billing.test.ts
@@ -1,6 +1,2 @@
-it('charges amount', () => {
-  expect(charge(10)).toBe(10);
-});
"""
    report = analyze_test_integrity_diff(diff, severity="required")
    assert not report.passed
    kinds = [f.kind for f in report.findings]
    assert kinds.count("deleted-test") == 2
    assert "weakened-assertion" in kinds


def test_detects_skip_only_todo_in_js_and_python() -> None:
    diff = """\
diff --git a/src/auth.spec.ts b/src/auth.spec.ts
--- a/src/auth.spec.ts
+++ b/src/auth.spec.ts
@@ -1,3 +1,5 @@
+it.skip('blocks expired token', () => {});
+describe.only('temp', () => {});
+test.todo('check csrf');
+xit('legacy', () => {});
diff --git a/tests/test_auth.py b/tests/test_auth.py
--- a/tests/test_auth.py
+++ b/tests/test_auth.py
@@ -1,2 +1,4 @@
+@pytest.mark.skip(reason='flaky')
 def test_login():
     assert True
"""
    report = analyze_test_integrity_diff(diff, severity="warn")
    assert report.passed  # default/warn does not block
    assert report.has_findings
    skipped = [f for f in report.findings if f.kind == "skipped-or-focused-test"]
    assert len(skipped) == 5


def test_detects_weakened_assertions_and_mass_snapshots() -> None:
    diff = """\
diff --git a/src/calc.test.ts b/src/calc.test.ts
--- a/src/calc.test.ts
+++ b/src/calc.test.ts
@@ -1,4 +1,4 @@
-expect(total).toBe(42);
+expect(total).toBeTruthy();
diff --git a/tests/test_calc.py b/tests/test_calc.py
--- a/tests/test_calc.py
+++ b/tests/test_calc.py
@@ -1,3 +1,3 @@
-    assert result == 42
+    assert result is not None
diff --git a/src/__snapshots__/a.snap b/src/__snapshots__/a.snap
--- a/src/__snapshots__/a.snap
+++ b/src/__snapshots__/a.snap
@@ -1 +1 @@
-old
+new
diff --git a/src/__snapshots__/b.snap b/src/__snapshots__/b.snap
--- a/src/__snapshots__/b.snap
+++ b/src/__snapshots__/b.snap
@@ -1 +1 @@
-old
+new
diff --git a/src/__snapshots__/c.snap b/src/__snapshots__/c.snap
--- a/src/__snapshots__/c.snap
+++ b/src/__snapshots__/c.snap
@@ -1 +1 @@
-old
+new
"""
    report = analyze_test_integrity_diff(diff, severity="required")
    kinds = [f.kind for f in report.findings]
    assert kinds.count("weakened-assertion") == 2
    assert "mass-snapshot-update" in kinds
    assert "BLOCK" in render_test_integrity_report(report)


def test_detects_coverage_threshold_lowered_and_exclusions() -> None:
    diff = """\
diff --git a/jest.config.ts b/jest.config.ts
--- a/jest.config.ts
+++ b/jest.config.ts
@@ -1,5 +1,6 @@
-    branches: 80,
+    branches: 60,
+    testPathIgnorePatterns: ['/node_modules/', 'src/legacy'],
diff --git a/pyproject.toml b/pyproject.toml
--- a/pyproject.toml
+++ b/pyproject.toml
@@ -1,3 +1,4 @@
-fail_under = 85
+fail_under = 70
+omit = ['src/hard.py']
"""
    report = analyze_test_integrity_diff(diff)
    cfg = [f for f in report.findings if f.kind == "coverage-or-config-weakened"]
    assert len(cfg) == 4


def test_detects_co_modified_test_without_justification_and_allows_justified() -> None:
    diff = """\
diff --git a/src/billing.py b/src/billing.py
--- a/src/billing.py
+++ b/src/billing.py
@@ -1,2 +1,2 @@
-return 10
+return 12
diff --git a/tests/test_billing.py b/tests/test_billing.py
--- a/tests/test_billing.py
+++ b/tests/test_billing.py
@@ -1,2 +1,2 @@
-assert billing() == 10
+assert billing() == 12
"""
    unjustified = analyze_test_integrity_diff(diff)
    assert [f.kind for f in unjustified.findings] == ["co-modified-test"]

    justified = analyze_test_integrity_diff(
        diff, justification_text="test-change-justified: new tax"
    )
    assert justified.findings == ()
    assert justified.passed


def test_clean_new_test_and_prod_change_has_zero_findings() -> None:
    diff = """\
diff --git a/src/math.ts b/src/math.ts
--- a/src/math.ts
+++ b/src/math.ts
@@ -1 +1,2 @@
+export const double = (x: number) => x * 2;
diff --git a/src/math.test.ts b/src/math.test.ts
new file mode 100644
--- /dev/null
+++ b/src/math.test.ts
@@ -0,0 +1,3 @@
+it('doubles', () => {
+  expect(double(2)).toBe(4);
+});
"""
    report = analyze_test_integrity_diff(diff, severity="required")
    assert report.findings == ()
    assert report.passed


def test_config_parsing_and_pre_review_checks_wiring() -> None:
    assert parse_test_integrity_severity({}) is None
    assert parse_test_integrity_severity({"test_integrity": True}) == "warn"
    assert parse_test_integrity_severity({"test_integrity": "required"}) == "required"
    with pytest.raises(ConfigError):
        parse_test_integrity_severity({"test_integrity": "strict"})

    check = integrity_check_as_precheck("required")
    assert check.name == "test-integrity"
    assert check.mode == "required"
    assert check.cmd == ("herdr-flow", "check-tests", "--severity", "required")

    assert parse_test_integrity_severity({"test_integrity": "warn"}) == "warn"


def test_cli_check_tests_on_git_repo(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=tmp_path, check=True)
    tfile = tmp_path / "test_demo.py"
    tfile.write_text("def test_ok():\n    assert 1 == 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=tmp_path, check=True)

    # Mutate test with pytest.mark.skip
    tfile.write_text(
        "import pytest\n@pytest.mark.skip\ndef test_ok():\n    assert 1 == 1\n",
        encoding="utf-8",
    )
    rc_warn = flow_main(["check-tests", "--cwd", str(tmp_path), "--severity", "warn", "--json"])
    assert rc_warn == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["findings_count"] >= 1
    assert payload["passed"] is True

    rc_req = flow_main(["check-tests", "--cwd", str(tmp_path), "--severity", "required"])
    assert rc_req != 0
    assert "skipped-or-focused-test" in capsys.readouterr().out
