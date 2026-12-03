"""A scripted world for the edge-case pack: one flow, fake gates, fake GitHub, fake herdr.

No agent, no herdr, no GitHub: ``gh`` answers are plain attributes and herdr is a recorder,
so a case reads as a short story (the diff changes, a gate stays silent, the PR is merged)
and asserts what herdr-flow decided. The watcher's review cycle, ``drain``, delivery and the
PR discovery check run for real.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from support.sandbox import default_config

from herdr_kit.adapters.fs_flow_state import FilesystemFlowState
from herdr_kit.cli import _legacy_flow
from herdr_kit.flow.application.wait import FlowWaiter, WaitRequest
from herdr_kit.flow.domain.progress import WaitTarget
from herdr_kit.shared.ports.herdr import CommandOutcome

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

KEY = "demo@acme-45-login"
URL = "https://example.invalid/pr/45"
DIFF = "ad82d5d8350d161e"
OTHER_DIFF = "0123456789abcdef"


@dataclass
class FakeHerdr:
    """Records what herdr-flow asks of herdr; a prompt to the worker can be made to fail."""

    prompts: list[tuple[str, str]] = field(default_factory=list)
    notes: list[tuple[str, str]] = field(default_factory=list)
    prompt_ok: bool = True

    def prompt_agent(self, name: str, text: str, _timeout_ms: int) -> CommandOutcome:
        self.prompts.append((name, text))
        return CommandOutcome(0, "") if self.prompt_ok else CommandOutcome(1, "agent_not_found")

    def notify(self, title: str, body: str) -> None:
        self.notes.append((title, body))

    def agent_info(self, _name: str) -> None:
        return None


class World:
    """One flow plus everything around it."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root = root
        self.state_dir = root / "state"
        self.state_dir.mkdir()
        self.herdr = FakeHerdr()
        self.logs: list[str] = []
        self.sent: list[str] = []
        self.diff = DIFF
        self.diff_lines = 40
        self.gate_status = "idle"
        self.pr: dict[str, str] | None = None
        self.title: str | None = "ACME-45: login"
        self.issues: list[str] = []
        self.late_hash: str | None = None
        self.config = default_config(root)
        self.config["repos"]["demo"]["commit_key_prefix"] = "ACME"
        self.state = FilesystemFlowState(self.state_dir, KEY)
        self.state.ensure()
        self.state.branch_file.write_text("acme-45-login\n", encoding="utf-8")
        self.state.base_file.write_text("main\n", encoding="utf-8")
        self.repo = _legacy_flow.resolve_flow(self.config, KEY, self.state_dir)
        self._patch(monkeypatch)

    def _patch(self, monkeypatch: pytest.MonkeyPatch) -> None:
        legacy = _legacy_flow
        monkeypatch.setattr(legacy, "HERDR", self.herdr)
        monkeypatch.setattr(legacy, "load_config", lambda _path: self.config)
        monkeypatch.setattr(legacy, "build_brief", lambda *_a, **_k: "brief")
        monkeypatch.setattr(legacy, "prompt_gates", lambda *_a, **_k: [])
        monkeypatch.setattr(legacy, "_agent_status", lambda _name: self.gate_status)
        monkeypatch.setattr(legacy, "candidate_hash", lambda *_a, **_k: self.diff)
        monkeypatch.setattr(legacy, "diff_lines", lambda *_a, **_k: self.diff_lines)
        monkeypatch.setattr(legacy, "flow_dir", lambda *_a: str(self.root))
        monkeypatch.setattr(legacy, "flow_pr", self._flow_pr)
        monkeypatch.setattr(legacy, "gh_json", self._gh_json)
        monkeypatch.setattr(legacy, "current_hash_or_none", lambda *_a, **_k: self.late_hash)
        monkeypatch.setattr(legacy, "create_issue", self._create_issue)

    def _flow_pr(self, *_args: object) -> dict[str, str] | None:
        """Like the real one: the PR found is remembered in the flow state."""
        if self.pr is not None:
            self.state.pr_file.write_text(self.pr["url"] + "\n", encoding="utf-8")
        return self.pr

    def _gh_json(self, _cwd: str, *_args: str) -> dict[str, str] | None:
        return None if self.title is None else {"title": self.title}

    def _create_issue(self, _state: object, _repo: object, path: Path, *_rest: Any) -> str:
        self.issues.append(path.name)
        path.unlink()
        return f"https://example.invalid/issues/{len(self.issues)}"

    # -- story ------------------------------------------------------------- #

    def verdict(self, role: str, value: str, diff: str | None = None) -> None:
        self.state.verdict_dir.mkdir(parents=True, exist_ok=True)
        path = self.state.verdict_dir / f"{role}.{diff or self.diff}"
        path.write_text(f"{value}\n", encoding="utf-8")

    def approve(self) -> None:
        for role in self.repo["gates"]:
            self.verdict(role, "pass")

    def finding(self, role: str, text: str = "main.py:3 blocker: fix it", diff: str = "-") -> Path:
        stamp = f"{len(list(self.state.inbox.glob('*.md'))):04d}"
        path = self.state.inbox / f"{role}-20261203T0130{stamp}-0001.md"
        path.write_text(f"<!-- herdr-flow role={role} diff={diff} -->\n{text}\n", encoding="utf-8")
        return path

    def at_round(self, number: int, reviewed: int | None = None) -> None:
        self.state.set_round(number)
        if reviewed is not None:
            self.state.set_reviewed_round(reviewed)

    def cycle(self) -> None:
        """One review cycle of the watcher, with the real drain behind it."""
        args = argparse.Namespace(config="unused", state_dir=self.state_dir, repo=KEY)
        _legacy_flow.run_cycle(
            args,
            self.repo,
            self.state,
            list(self.repo["gates"]),
            {},
            str(self.root),
            self.diff,
            self.logs.append,
            self.sent.append,
        )

    def discover_pr(self) -> None:
        """The watcher notices (or not) the PR the developer opened."""
        _legacy_flow.check_awaited_delivery(self.config, self.repo, self.state, self.logs.append)

    def worker_prompts(self) -> list[str]:
        return [text for name, text in self.herdr.prompts if name == self.repo["worker"]]

    def wait_until_pr(self) -> str:
        """``herdr-flow wait --until pr --timeout 0`` on this flow: reached, capped or timeout."""

        class Clock:
            now = 0.0

            def monotonic(self) -> float:
                return self.now

            def sleep(self, seconds: float) -> None:
                self.now += seconds

        request = WaitRequest(KEY, WaitTarget.PR, tuple(self.repo["gates"]), 2, 0, 1.0)
        return FlowWaiter(self.state, Clock()).wait(request).state.value
