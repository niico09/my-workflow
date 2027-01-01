"""Flow state on the filesystem: one directory per flow key.

Layout under the state root (default ``$XDG_STATE_HOME/herdr/flow``)::

    <key>/round            correction rounds sent ("N\\n")
    <key>/reviewed_round   last round the gates reviewed (-1 = never)
    <key>/inbox/*.md       pending findings
    <key>/archive/         drained, reset and issue-routed findings
    <key>/verdicts/<role>.<diff_hash>   "pass" | "fail"
    <key>/test_baseline    tests the base runs ("N\\n"); absent until a gate proves one
    <key>/processed_hash   last diff the review cycle finished with
    <key>/PRECHECK_BLOCKED.md   prechecks the base fails too: a human has to act
    <key>/cwd, branch, base_branch, pr_url, awaiting_pr, contract_sent, issues
    <key>/delivery_issue   why the discovered PR is not accepted yet (absent when it is)
    <key>/delivery_accepted   PR URL the owner confirmed with ``accept-delivery``
    <key>/task.md          task text given to ``arm --task-file``
    <key>/agent_suffix     suffix given to ``arm --agent-suffix`` ("s\\n")
    <key>/events.jsonl     who asked / what ran / result, metadata only (see flow.domain.events)
    <key>/lock, cycle.lock, watch.log, index-cache/

The key is used verbatim as a relative path, so a key with ``/`` nests directories
(a documented legacy quirk).
"""

from __future__ import annotations

import fcntl
import os
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from herdr_kit.flow.domain.errors import CorruptStateError
from herdr_kit.flow.domain.events import FlowEvent, parse_log

if TYPE_CHECKING:
    from pathlib import Path
    from typing import TextIO

    from herdr_kit.shared.ports.flow_state import FlowTraceSink


def _read_stripped(path: Path) -> str | None:
    """File content stripped, ``None`` when the file is missing or blank."""
    if not path.exists():
        return None
    return path.read_text(encoding="utf-8").strip() or None


class FilesystemFlowState:
    """State of one flow key; implements :class:`~herdr_kit.shared.ports.flow_state.FlowState`."""

    def __init__(self, root: Path, name: str, *, trace_sink: FlowTraceSink | None = None) -> None:
        self.name = name
        self.root = root / name
        self._trace_sink = trace_sink
        self.inbox = self.root / "inbox"
        self.archive = self.root / "archive"
        self.round_file = self.root / "round"
        self.reviewed_file = self.root / "reviewed_round"
        self.lock_file = self.root / "lock"
        self.cwd_file = self.root / "cwd"
        self.verdict_dir = self.root / "verdicts"
        self.test_baseline_file = self.root / "test_baseline"
        self.cycle_lock_file = self.root / "cycle.lock"
        self.watch_log = self.root / "watch.log"
        self.processed_file = self.root / "processed_hash"
        self.precheck_hold_file = self.root / "PRECHECK_BLOCKED.md"
        self.contract_file = self.root / "contract_sent"
        self.pr_file = self.root / "pr_url"
        self.base_file = self.root / "base_branch"
        self.branch_file = self.root / "branch"
        self.issues_file = self.root / "issues"
        self.events_file = self.root / "events.jsonl"
        self.awaiting_file = self.root / "awaiting_pr"
        self.delivery_issue_file = self.root / "delivery_issue"
        self.delivery_accepted_file = self.root / "delivery_accepted"
        self.task_file = self.root / "task.md"
        self.implementation_notes_file = self.root / "implementation-notes.md"
        self.agent_suffix_file = self.root / "agent_suffix"
        self.langsmith_cursor_file = self.root / "langsmith_cursor"

    def record_event(  # noqa: PLR0913 (one keyword per optional metadata field)
        self,
        actor: str,
        action: str,
        result: str,
        round_number: int | None = None,
        *,
        duration_ms: int | None = None,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
    ) -> None:
        """Append one event; an I/O failure is ignored so the log never breaks the flow.

        Raises :class:`~herdr_kit.flow.domain.events.InvalidEventError` for an action or
        result outside the vocabulary: that is a bug in the caller, not a runtime condition.
        """
        event = FlowEvent(
            datetime.now(UTC).astimezone(),
            actor,
            action,
            result,
            round_number,
            duration_ms=duration_ms,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            with self.events_file.open("a", encoding="utf-8") as handle:
                handle.write(event.to_line() + "\n")
        except OSError:
            return
        self._notify_trace_sink()

    def _notify_trace_sink(self) -> None:
        sink = self._trace_sink
        if sink is None:
            if not os.environ.get("LANGSMITH_API_KEY", "").strip():
                return
            try:
                from herdr_kit.adapters.langsmith_traces import (  # noqa: PLC0415 (optional dep)
                    default_live_sink,
                )
            except ImportError:
                return
            sink = default_live_sink()
            if sink is None:
                return
        try:
            sink.on_event_recorded(self.name, self.root)
        except Exception:  # noqa: BLE001 (best-effort sink must never break flow)
            return

    def events(self) -> list[FlowEvent]:
        try:
            return parse_log(self.events_file.read_text(encoding="utf-8"))
        except OSError:
            return []

    def ensure(self) -> None:
        self.inbox.mkdir(parents=True, exist_ok=True)

    # -- rounds ------------------------------------------------------------- #

    def _int(self, path: Path, missing: int) -> int:
        if not path.exists():
            return missing
        try:
            return int(path.read_text(encoding="utf-8").strip())
        except ValueError as exc:
            raise CorruptStateError(f"{path}: not an integer") from exc

    def round(self) -> int:
        return self._int(self.round_file, 0)

    def set_round(self, value: int) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self.round_file.write_text(f"{value}\n", encoding="utf-8")

    def reviewed_round(self) -> int:
        # -1 means "never reviewed". Round 0 is a real, reviewable state: it is the
        # work the worker produced before any correction round happened.
        return self._int(self.reviewed_file, -1)

    def set_reviewed_round(self, value: int) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self.reviewed_file.write_text(f"{value}\n", encoding="utf-8")

    # -- inbox and review --------------------------------------------------- #

    def pending(self) -> list[Path]:
        if not self.inbox.is_dir():
            return []
        return sorted(path for path in self.inbox.glob("*.md") if path.is_file())

    def pending_count(self) -> int:
        return len(self.pending())

    def processed_hash(self) -> str | None:
        return _read_stripped(self.processed_file)

    def verdict(self, role: str, diff_hash: str) -> str | None:
        path = self.verdict_dir / f"{role}.{diff_hash}"
        return path.read_text(encoding="utf-8").strip() if path.exists() else None

    # -- test evidence ------------------------------------------------------ #

    def test_baseline(self) -> int | None:
        """How many tests the base runs, ``None`` when no gate has proven it yet."""
        text = _read_stripped(self.test_baseline_file)
        return int(text) if text is not None and text.isdecimal() else None

    def save_test_baseline(self, count: int) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self.test_baseline_file.write_text(f"{count}\n", encoding="utf-8")

    def raise_test_baseline(self, count: int) -> None:
        """Keep the largest count seen: a later run may add tests, never lose them quietly."""
        current = self.test_baseline()
        if current is None or count > current:
            self.save_test_baseline(count)

    def clear_test_baseline(self) -> None:
        self.test_baseline_file.unlink(missing_ok=True)

    # -- delivery ----------------------------------------------------------- #

    def pr_url(self) -> str | None:
        return _read_stripped(self.pr_file)

    def awaiting_pr(self) -> bool:
        return self.awaiting_file.exists()

    def delivery_issue(self) -> str | None:
        return _read_stripped(self.delivery_issue_file)

    def save_delivery_issue(self, message: str) -> bool:
        """Record why the PR is not accepted; ``True`` when this is news (a new message)."""
        if self.delivery_issue() == message:
            return False
        self.root.mkdir(parents=True, exist_ok=True)
        self.delivery_issue_file.write_text(message + "\n", encoding="utf-8")
        return True

    def clear_delivery_issue(self) -> None:
        self.delivery_issue_file.unlink(missing_ok=True)

    def accepted_delivery(self) -> str | None:
        """The PR URL the owner confirmed with ``accept-delivery``."""
        return _read_stripped(self.delivery_accepted_file)

    def accept_delivery(self, url: str) -> None:
        """The owner confirms ``url`` as the delivery: the issue and the wait end."""
        self.root.mkdir(parents=True, exist_ok=True)
        self.delivery_accepted_file.write_text(f"{url}\n", encoding="utf-8")
        self.clear_delivery_issue()
        self.awaiting_file.unlink(missing_ok=True)

    # -- onboarding --------------------------------------------------------- #

    def task(self) -> str | None:
        return _read_stripped(self.task_file)

    def save_task(self, text: str | None) -> None:
        if text is None:
            self.task_file.unlink(missing_ok=True)
            return
        self.root.mkdir(parents=True, exist_ok=True)
        self.task_file.write_text(text, encoding="utf-8")

    def contract_sent(self) -> bool:
        return self.contract_file.exists()

    def mark_contract_sent(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self.contract_file.write_text("1\n", encoding="utf-8")

    # -- naming ------------------------------------------------------------ #

    def agent_suffix(self) -> str | None:
        return _read_stripped(self.agent_suffix_file)

    def save_agent_suffix(self, suffix: str | None) -> None:
        if suffix is None:
            self.agent_suffix_file.unlink(missing_ok=True)
            return
        self.root.mkdir(parents=True, exist_ok=True)
        self.agent_suffix_file.write_text(f"{suffix}\n", encoding="utf-8")

    # -- locks -------------------------------------------------------------- #

    def lock(self) -> TextIO | None:
        return self.lock_on(self.lock_file)

    def lock_on(self, path: Path) -> TextIO | None:
        """An exclusive non-blocking lock on ``path``; ``None`` when another holds it."""
        self.root.mkdir(parents=True, exist_ok=True)
        handle = path.open("a+")
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return None
        return handle


def read_flow_events(root: Path) -> dict[str, list[FlowEvent]]:
    """Every flow's events under a state root, by flow key (a key may nest directories)."""
    logs: dict[str, list[FlowEvent]] = {}
    if not root.is_dir():
        return logs
    for path in sorted(root.rglob("events.jsonl")):
        try:
            logs[path.parent.relative_to(root).as_posix()] = parse_log(
                path.read_text(encoding="utf-8")
            )
        except OSError:
            continue
    return logs


class FilesystemFlowStore:
    """:class:`~herdr_kit.shared.ports.flow_state.FlowStateStore` rooted at one directory."""

    def __init__(self, root: Path) -> None:
        self._root = root

    def for_key(self, key: str) -> FilesystemFlowState:
        return FilesystemFlowState(self._root, key)
