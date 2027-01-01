"""Read-only GitHub CLI + local git source for building review-eval datasets."""

from __future__ import annotations

import json
import re
import subprocess
from typing import TYPE_CHECKING, cast

from herdr_kit.adapters.langsmith_traces import collect_secret_values
from herdr_kit.evals.domain.dataset_builder import BlameHit, MergedPR, parse_iso_timestamp
from herdr_kit.verification.domain.secrets import MASK, redact

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

    CommandRunner = Callable[[list[str], Path | None], tuple[int, str, str]]

_BLAME_HEADER_RE = re.compile(r"^(?P<sha>[0-9a-f]{40})\s+\d+\s+(?P<line>\d+)(?:\s+\d+)?$")
_LITERAL_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\blsv2_(?:pt|sk)_[A-Za-z0-9_]{16,}\b"),
    re.compile(r"\bsk-(?:proj-|live-|test-)?[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
    re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}\b"),
    re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._-]{20,}"),
)


def default_redactor(environ: Mapping[str, str] | None = None) -> Callable[[str], str]:
    """Redact env secrets via verification.domain.secrets.redact plus common literal tokens."""
    secrets = collect_secret_values(environ or {})

    def _clean(text: str) -> str:
        out = redact(text, secrets) if secrets else text
        for pattern in _LITERAL_SECRET_PATTERNS:
            out = pattern.sub(
                lambda m: f"{m.group(1)}{MASK}" if m.lastindex else MASK,
                out,
            )
        return out

    return _clean


def _run_cmd(argv: list[str], cwd: Path | None) -> tuple[int, str, str]:
    proc = subprocess.run(  # noqa: S603 (fixed argv, no shell)
        argv,
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode, proc.stdout, proc.stderr


def parse_porcelain_blame(output: str, file_path: str) -> list[BlameHit]:
    """Parse ``git blame --porcelain`` stdout into :class:`BlameHit` rows."""
    hits: list[BlameHit] = []
    for line in output.splitlines():
        match = _BLAME_HEADER_RE.match(line)
        if match is not None:
            hits.append(
                BlameHit(
                    file=file_path,
                    line=int(match.group("line")),
                    commit_sha=match.group("sha"),
                )
            )
    return hits


def _parse_pr_json(raw: dict[str, object]) -> MergedPR | None:
    number = raw.get("number")
    title = raw.get("title")
    if not isinstance(number, int) or not isinstance(title, str):
        return None
    body = raw.get("body")
    labels_raw = raw.get("labels")
    labels: list[str] = []
    if isinstance(labels_raw, list):
        for item in cast("list[object]", labels_raw):
            if isinstance(item, dict):
                name = cast("dict[str, object]", item).get("name")
                if isinstance(name, str):
                    labels.append(name)
            elif isinstance(item, str):
                labels.append(item)
    merge_commit: str | None = None
    mc_raw = raw.get("mergeCommit")
    if isinstance(mc_raw, dict):
        oid = cast("dict[str, object]", mc_raw).get("oid")
        if isinstance(oid, str) and oid:
            merge_commit = oid
    elif isinstance(raw.get("merge_commit_sha"), str):
        sha = cast("str", raw["merge_commit_sha"])
        merge_commit = sha or None
    merged_at = raw.get("mergedAt") or raw.get("merged_at") or ""
    url = raw.get("url") or raw.get("html_url") or ""
    author_raw = raw.get("author") or raw.get("user")
    author = ""
    if isinstance(author_raw, dict):
        login = cast("dict[str, object]", author_raw).get("login")
        if isinstance(login, str):
            author = login
    additions = raw.get("additions")
    deletions = raw.get("deletions")
    changed_files = raw.get("changedFiles") or raw.get("changed_files")
    return MergedPR(
        number=number,
        title=title,
        body=body if isinstance(body, str) else "",
        labels=tuple(labels),
        merge_commit=merge_commit,
        merged_at=merged_at if isinstance(merged_at, str) else "",
        url=url if isinstance(url, str) else "",
        author=author,
        additions=additions if isinstance(additions, int) else 0,
        deletions=deletions if isinstance(deletions, int) else 0,
        changed_files=changed_files if isinstance(changed_files, int) else 0,
    )


class GhGitDatasetSource:
    """Read-only ``gh`` + local ``git`` implementation of :class:`ReviewDatasetSource`."""

    def __init__(
        self,
        repo_path: Path | None = None,
        *,
        runner: CommandRunner = _run_cmd,
        gh_executable: str = "gh",
        git_executable: str = "git",
    ) -> None:
        self._repo_path = repo_path
        self._runner = runner
        self._gh = gh_executable
        self._git = git_executable
        self._commit_pr_cache: dict[str, MergedPR | None] = {}
        self._exists_cache: dict[str, bool] = {}

    def list_merged_prs(self, repo: str, *, since: str | None, limit: int) -> list[MergedPR]:
        argv = [
            self._gh,
            "pr",
            "list",
            "--repo",
            repo,
            "--state",
            "merged",
            "--limit",
            str(limit),
            "--json",
            "number,title,body,labels,mergeCommit,mergedAt,url,author,additions,deletions,changedFiles",
        ]
        if since:
            argv.extend(["--search", f"merged:>={since}"])
        code, stdout, stderr = self._runner(argv, None)
        if code != 0:
            raise RuntimeError(f"gh pr list failed ({code}): {stderr.strip()[:200]}")
        payload = json.loads(stdout or "[]")
        if not isinstance(payload, list):
            return []
        since_dt = parse_iso_timestamp(since) if since else None
        prs: list[MergedPR] = []
        for item in cast("list[object]", payload):
            if not isinstance(item, dict):
                continue
            parsed = _parse_pr_json(cast("dict[str, object]", item))
            if parsed is None:
                continue
            if since_dt is not None:
                pr_dt = parse_iso_timestamp(parsed.merged_at)
                if pr_dt is not None and pr_dt < since_dt:
                    continue
            prs.append(parsed)
        return prs

    def commit_exists_locally(self, commit_sha: str) -> bool:
        if self._repo_path is None or not commit_sha:
            return False
        if commit_sha in self._exists_cache:
            return self._exists_cache[commit_sha]
        code, _, _ = self._runner(
            [self._git, "cat-file", "-e", f"{commit_sha}^{{commit}}"],
            self._repo_path,
        )
        exists = code == 0
        self._exists_cache[commit_sha] = exists
        return exists

    def parent_commit(self, commit_sha: str) -> str | None:
        if self._repo_path is None:
            return None
        code, stdout, _ = self._runner(
            [self._git, "rev-parse", f"{commit_sha}^1"],
            self._repo_path,
        )
        sha = stdout.strip()
        return sha if code == 0 and sha else None

    def get_commit_diff(self, commit_sha: str) -> str | None:
        if self._repo_path is None:
            return None
        parent = self.parent_commit(commit_sha)
        if parent is None:
            return None
        code, stdout, _ = self._runner(
            [self._git, "diff", "--no-color", parent, commit_sha],
            self._repo_path,
        )
        return stdout if code == 0 and stdout.strip() else None

    def get_pr_diff(self, repo: str, pr_number: int) -> str | None:
        code, stdout, _ = self._runner(
            [self._gh, "pr", "diff", str(pr_number), "--repo", repo],
            None,
        )
        return stdout if code == 0 and stdout.strip() else None

    def get_pr_diff_stat(self, repo: str, pr_number: int, commit_sha: str | None) -> str:
        if commit_sha and self.commit_exists_locally(commit_sha):
            parent = self.parent_commit(commit_sha)
            if parent is not None:
                code, stdout, _ = self._runner(
                    [self._git, "diff", "--stat", "--no-color", parent, commit_sha],
                    self._repo_path,
                )
                if code == 0 and stdout.strip():
                    return stdout.strip()
        code, stdout, _ = self._runner(
            [self._gh, "pr", "view", str(pr_number), "--repo", repo, "--json", "files"],
            None,
        )
        if code != 0 or not stdout.strip():
            return f"PR #{pr_number}"
        try:
            data = json.loads(stdout)
        except json.JSONDecodeError:
            return f"PR #{pr_number}"
        files = cast("dict[str, object]", data).get("files") if isinstance(data, dict) else None
        if not isinstance(files, list):
            return f"PR #{pr_number}"
        lines: list[str] = []
        for item in cast("list[object]", files):
            if isinstance(item, dict):
                f = cast("dict[str, object]", item)
                lines.append(
                    f"{f.get('path', '?')} (+{f.get('additions', 0)}/-{f.get('deletions', 0)})"
                )
        return "\n".join(lines) or f"PR #{pr_number}"

    def get_pr_files(self, repo: str, pr_number: int, commit_sha: str | None) -> list[str]:
        if commit_sha and self.commit_exists_locally(commit_sha):
            parent = self.parent_commit(commit_sha)
            if parent is not None:
                code, stdout, _ = self._runner(
                    [self._git, "diff", "--name-only", parent, commit_sha],
                    self._repo_path,
                )
                if code == 0:
                    return [line.strip() for line in stdout.splitlines() if line.strip()]
        code, stdout, _ = self._runner(
            [self._gh, "pr", "view", str(pr_number), "--repo", repo, "--json", "files"],
            None,
        )
        if code != 0 or not stdout.strip():
            return []
        try:
            data = json.loads(stdout)
        except json.JSONDecodeError:
            return []
        files = cast("dict[str, object]", data).get("files") if isinstance(data, dict) else None
        if not isinstance(files, list):
            return []
        result: list[str] = []
        for item in cast("list[object]", files):
            if isinstance(item, dict):
                path = cast("dict[str, object]", item).get("path")
                if isinstance(path, str):
                    result.append(path)
        return result

    def blame_lines(
        self, commit_sha: str, file_path: str, start_line: int, end_line: int
    ) -> list[BlameHit]:
        if self._repo_path is None:
            return []
        code, stdout, _ = self._runner(
            [
                self._git,
                "blame",
                "--porcelain",
                "-L",
                f"{start_line},{end_line}",
                commit_sha,
                "--",
                file_path,
            ],
            self._repo_path,
        )
        if code != 0:
            return []
        return parse_porcelain_blame(stdout, file_path)

    def find_pr_for_commit(self, repo: str, commit_sha: str) -> MergedPR | None:
        if commit_sha in self._commit_pr_cache:
            return self._commit_pr_cache[commit_sha]
        code, stdout, _ = self._runner(
            [self._gh, "api", f"repos/{repo}/commits/{commit_sha}/pulls"],
            None,
        )
        found: MergedPR | None = None
        if code == 0 and stdout.strip():
            try:
                payload = json.loads(stdout)
            except json.JSONDecodeError:
                payload = []
            if isinstance(payload, list):
                for item in cast("list[object]", payload):
                    if isinstance(item, dict):
                        item_dict = cast("dict[str, object]", item)
                        if item_dict.get("merged_at"):
                            found = _parse_pr_json(item_dict)
                        if found is not None:
                            break
        self._commit_pr_cache[commit_sha] = found
        return found
