"""GitHost over the GitHub CLI.

``pr_head`` reads a PR (``gh pr view <url> --json
headRefName,baseRefName,state,headRefOid``, read-only). ``merged_pr_titles`` lists merged
PR titles (``gh pr list``, read-only, for the report's revert rate). ``comment`` posts with
``gh pr comment <url> --body-file <file>``: the body goes through a temporary file
(never the command line) that is removed once ``gh`` returns; used only when the owner
asks for PR comments (``--comment-prs``).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from herdr_kit.adapters.process import run_process
from herdr_kit.verification.application.ports import GitHostError, PrHead, PrState

if TYPE_CHECKING:
    from herdr_kit.adapters.process import CommandRunner, ProcessResult

COMMENT_TIMEOUT_S = 60.0
VIEW_TIMEOUT_S = 60.0
_OID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


class GhCliHost:
    def __init__(self, runner: CommandRunner = run_process, *, executable: str = "gh") -> None:
        self._runner = runner
        self._executable = executable

    def pr_head(self, pr_url: str) -> PrHead:
        argv = [
            self._executable,
            *("pr", "view", pr_url, "--json", "headRefName,baseRefName,state,headRefOid"),
        ]
        result = self._call(argv, "gh pr view", VIEW_TIMEOUT_S)
        if result.returncode != 0:
            raise GitHostError(f"gh pr view {pr_url}: {_detail(result)}")
        try:
            document = json.loads(result.stdout)
            head, base = document["headRefName"], document["baseRefName"]
            state = PrState(document["state"])
            oid = document.get("headRefOid")
        except (ValueError, KeyError, TypeError) as exc:
            raise GitHostError(f"gh pr view {pr_url}: unexpected output: {exc}") from exc
        if not isinstance(head, str) or not head or not isinstance(base, str) or not base:
            raise GitHostError(f"gh pr view {pr_url}: no head or base branch")
        if not isinstance(oid, str) or not _OID.fullmatch(oid):
            raise GitHostError(f"gh pr view {pr_url}: no head commit")
        return PrHead(head, base, state, oid)

    def merged_pr_titles(self, repo: str | None, limit: int, cwd: str | None = None) -> list[str]:
        """Titles of the newest ``limit`` merged PRs (``gh pr list``, read-only), newest first.

        ``repo`` is ``OWNER/REPO``; ``None`` means the repository of ``cwd``.
        Raises :class:`GitHostError`."""
        argv = [
            self._executable,
            *("pr", "list", "--state", "merged", "--limit", str(limit), "--json", "title"),
        ]
        if repo:
            argv += ["--repo", repo]
        try:
            result = self._runner(argv, cwd=cwd, timeout_s=VIEW_TIMEOUT_S)
        except FileNotFoundError as exc:
            raise GitHostError(f"gh not found: {exc}") from exc
        except subprocess.TimeoutExpired as exc:
            raise GitHostError(f"gh pr list timed out after {VIEW_TIMEOUT_S:g}s") from exc
        if result.returncode != 0:
            raise GitHostError(f"gh pr list: {_detail(result)}")
        try:
            rows = json.loads(result.stdout)
            titles = [row["title"] for row in rows]
        except (ValueError, KeyError, TypeError) as exc:
            raise GitHostError(f"gh pr list: unexpected output: {exc}") from exc
        if not all(isinstance(title, str) for title in titles):
            raise GitHostError("gh pr list: unexpected output: a title is not text")
        return titles

    def comment(self, pr_url: str, body: str) -> None:
        fd, name = tempfile.mkstemp(prefix="herdr-orq-comment-", suffix=".md")
        body_file = Path(name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(body)
            argv = [self._executable, "pr", "comment", pr_url, "--body-file", str(body_file)]
            result = self._call(argv, "gh pr comment", COMMENT_TIMEOUT_S)
        finally:
            body_file.unlink(missing_ok=True)
        if result.returncode != 0:
            raise GitHostError(f"gh pr comment {pr_url}: {_detail(result)}")

    def _call(self, argv: list[str], what: str, timeout_s: float) -> ProcessResult:
        try:
            return self._runner(argv, timeout_s=timeout_s)
        except FileNotFoundError as exc:
            raise GitHostError(f"gh not found: {exc}") from exc
        except subprocess.TimeoutExpired as exc:
            raise GitHostError(f"{what} timed out after {timeout_s:g}s") from exc


def _detail(result: ProcessResult) -> str:
    return (result.stderr or result.stdout or f"exit {result.returncode}").strip()
