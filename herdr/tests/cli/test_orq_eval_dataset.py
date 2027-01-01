"""End-to-end offline tests for GhGitDatasetSource and ``herdr-orq eval-dataset build``."""

from __future__ import annotations

import json
import subprocess
from typing import TYPE_CHECKING

from herdr_kit.adapters.gh_dataset_source import GhGitDatasetSource, default_redactor
from herdr_kit.adapters.review_case_file import JsonlCaseStore
from herdr_kit.cli.exit_codes import EXIT_OK
from herdr_kit.cli.orq import build_parser
from herdr_kit.cli.orq_eval_dataset import run_eval_dataset
from herdr_kit.verification.domain.secrets import MASK

if TYPE_CHECKING:
    from pathlib import Path


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _commit_file(repo: Path, rel: str, content: str, message: str) -> str:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    _git(repo, "add", rel)
    _git(repo, "commit", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


def test_eval_dataset_build_mines_bug_and_clean_prs_with_real_git_blame(tmp_path: Path) -> None:
    repo = tmp_path / "demo-repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")

    _commit_file(repo, "README.md", "# demo\n", "init")
    secret_token = "ghp_" + "secretTokenForDatasetTest1234567890"
    sha_bug_intro = _commit_file(
        repo,
        "src/calc.py",
        f'TOKEN = "{secret_token}"\ndef divide(a, b):\n    return a / b\n',
        "feat: add calculator (#10)",
    )
    sha_clean = _commit_file(
        repo,
        "src/helper.py",
        'def greet(name: str) -> str:\n    return f"hi {name}"\n',
        "feat: add greet helper (#11)",
    )
    sha_fix = _commit_file(
        repo,
        "src/calc.py",
        f'TOKEN = "{secret_token}"\ndef divide(a, b):\n    return a / b if b else 0\n',
        "fix: prevent zero division (#12)",
    )
    sha_huge = _commit_file(
        repo,
        "src/huge.py",
        "\n".join(f"line_{i} = {i}" for i in range(400)) + "\n",
        "feat: huge generated table (#13)",
    )

    fake_prs: list[dict[str, object]] = [
        {
            "number": 13,
            "title": "feat: huge generated table",
            "body": "",
            "labels": [],
            "mergeCommit": {"oid": sha_huge},
            "mergedAt": "2026-12-15T10:00:00Z",
            "url": "https://github.com/acme/demo/pull/13",
            "author": {"login": "dev"},
            "additions": 400,
            "deletions": 0,
            "changedFiles": 1,
        },
        {
            "number": 12,
            "title": "fix: prevent zero division",
            "body": "fixes division bug",
            "labels": [{"name": "bug"}],
            "mergeCommit": {"oid": sha_fix},
            "mergedAt": "2026-12-10T10:00:00Z",
            "url": "https://github.com/acme/demo/pull/12",
            "author": {"login": "dev"},
            "additions": 1,
            "deletions": 1,
            "changedFiles": 1,
        },
        {
            "number": 11,
            "title": "feat: add greet helper",
            "body": "",
            "labels": [],
            "mergeCommit": {"oid": sha_clean},
            "mergedAt": "2026-12-05T10:00:00Z",
            "url": "https://github.com/acme/demo/pull/11",
            "author": {"login": "dev"},
            "additions": 2,
            "deletions": 0,
            "changedFiles": 1,
        },
        {
            "number": 10,
            "title": "feat: add calculator",
            "body": "",
            "labels": [],
            "mergeCommit": {"oid": sha_bug_intro},
            "mergedAt": "2026-12-01T10:00:00Z",
            "url": "https://github.com/acme/demo/pull/10",
            "author": {"login": "dev"},
            "additions": 3,
            "deletions": 0,
            "changedFiles": 1,
        },
    ]

    def runner(argv: list[str], cwd: Path | None) -> tuple[int, str, str]:
        if argv[0] == "git":
            proc = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, check=False)
            return proc.returncode, proc.stdout, proc.stderr
        if argv[:3] == ["gh", "pr", "list"]:
            return 0, json.dumps(fake_prs), ""
        if argv[:2] == ["gh", "api"] and f"commits/{sha_bug_intro}/pulls" in argv[2]:
            return (
                0,
                json.dumps(
                    [
                        {
                            "number": 10,
                            "title": "feat: add calculator",
                            "merged_at": "2026-12-01T10:00:00Z",
                        }
                    ]
                ),
                "",
            )
        return 1, "", f"unexpected command: {argv}"

    source = GhGitDatasetSource(repo_path=repo, runner=runner)
    out_file = tmp_path / "evals" / "local" / "demo.jsonl"
    args = build_parser().parse_args(
        [
            "eval-dataset",
            "build",
            "--repo",
            "acme/demo",
            "--repo-path",
            str(repo),
            "--max-diff-bytes",
            "1000",
            "--clean-ratio",
            "1.0",
            "--holdout",
            "0.2",
            "--out",
            str(out_file),
            "--json",
        ]
    )
    lines: list[str] = []
    code = run_eval_dataset(
        args,
        source=source,
        redactor=default_redactor({}),
        out=lines.append,
    )
    assert code == EXIT_OK
    summary = json.loads("\n".join(lines))
    assert summary["bug_cases"] == 1
    assert summary["clean_cases"] == 1
    assert summary["discarded"].get("clean_size_out_of_range", 0) >= 1

    cases = JsonlCaseStore(out_file).load()
    assert len(cases) == 2
    by_pr = {c.pr_number: c for c in cases}
    bug_case = by_pr[10]
    assert bug_case.label.verdict == "fail"
    assert len(bug_case.root_causes) == 1
    assert bug_case.root_causes[0].fix_pr == 12
    assert bug_case.root_causes[0].spans[0].file == "src/calc.py"
    assert secret_token not in bug_case.input.diff_excerpt
    assert MASK in bug_case.input.diff_excerpt

    clean_case = by_pr[11]
    assert clean_case.label.verdict == "pass"
    assert clean_case.root_causes == ()
    assert "clean-pr" in clean_case.tags
