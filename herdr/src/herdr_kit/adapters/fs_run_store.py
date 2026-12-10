""":class:`~herdr_kit.orchestration.application.ports.RunStore` on the filesystem.

Layout of ``<parent>/.herdr/runs/<run-id>/``: ``state.json`` and ``plan.json`` (both
replaced atomically), ``contract.md`` and ``tasks/<task-id>.md`` (derived from the plan
for the developer agents), ``events.jsonl`` (append-only journal) and, once verified,
``report.md`` with its ``evidence/`` folder; ``IMPOSSIBLE/<task>.md`` for each task whose
flow hit its round cap.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from herdr_kit.adapters.atomic_file import write_atomic
from herdr_kit.orchestration.application.ports import RunExistsError, RunNotFoundError
from herdr_kit.orchestration.domain.journal import JournalEntry
from herdr_kit.orchestration.domain.run import RunId, RunState, RunStateFormatError
from herdr_kit.planning.domain.plan import Plan, PlanFormatError, task_markdown

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

STATE_FILE = "state.json"
PLAN_FILE = "plan.json"
CONTRACT_FILE = "contract.md"
TASKS_DIR = "tasks"
EVENTS_FILE = "events.jsonl"
REPORT_FILE = "report.md"
EVIDENCE_DIR = "evidence"
IMPOSSIBLE_DIR = "IMPOSSIBLE"


def _dump(document: object) -> str:
    return json.dumps(document, indent=2, ensure_ascii=False) + "\n"


class FilesystemRunStore:
    def __init__(
        self,
        parent: Path,
        *,
        on_create: Callable[[RunId], None] | None = None,
        on_event: Callable[[RunId, JournalEntry], None] | None = None,
    ) -> None:
        """``on_create`` runs once a new run's folder and state exist (herdr-orq claims
        the run there, before planning starts); ``on_event`` runs after each journal
        entry is appended (herdr-orq prints its progress there)."""
        self._root = parent.resolve() / ".herdr" / "runs"
        self._on_create = on_create
        self._on_event = on_event

    def run_dir(self, run_id: RunId) -> Path:
        return self._root / str(run_id)

    def create(self, state: RunState) -> None:
        run_dir = self.run_dir(state.run_id)
        try:
            run_dir.mkdir(parents=True)
        except FileExistsError as exc:
            raise RunExistsError(f"run {state.run_id} already exists: {run_dir}") from exc
        self.save(state)
        self.append_event(state.run_id, JournalEntry(state.created_at, "created"))
        if self._on_create is not None:
            self._on_create(state.run_id)

    def load(self, run_id: RunId) -> RunState:
        path = self.run_dir(run_id) / STATE_FILE
        try:
            raw = path.read_text(encoding="utf-8")
        except FileNotFoundError as exc:
            raise RunNotFoundError(f"no run {run_id} under {self._root}") from exc
        try:
            return RunState.from_document(json.loads(raw))
        except json.JSONDecodeError as exc:
            raise RunStateFormatError(f"{path}: invalid JSON: {exc}") from exc

    def write_impossible(self, run_id: RunId, task_id: str, text: str) -> str:
        path = self.run_dir(run_id) / IMPOSSIBLE_DIR / f"{task_id}.md"
        write_atomic(path, text)
        return str(path)

    def write_report(self, run_id: RunId, text: str) -> str:
        path = self.run_dir(run_id) / REPORT_FILE
        write_atomic(path, text)
        return str(path)

    def save(self, state: RunState) -> None:
        write_atomic(self.run_dir(state.run_id) / STATE_FILE, _dump(state.to_document()))

    def list_ids(self) -> list[RunId]:
        if not self._root.is_dir():
            return []
        ids: list[RunId] = []
        for entry in self._root.iterdir():
            try:
                run_id = RunId.parse(entry.name)
            except ValueError:
                continue
            if (entry / STATE_FILE).is_file():
                ids.append(run_id)
        return sorted(ids)

    def save_plan(self, run_id: RunId, plan: Plan) -> str:
        run_dir = self.run_dir(run_id)
        tasks_dir = run_dir / TASKS_DIR
        write_atomic(run_dir / PLAN_FILE, _dump(plan.to_document()))
        contract = run_dir / CONTRACT_FILE
        if plan.api_contract:
            write_atomic(contract, plan.api_contract.strip() + "\n")
        else:
            contract.unlink(missing_ok=True)
        current = {f"{t.id}.md" for t in plan.tasks}
        if tasks_dir.is_dir():
            for stale in tasks_dir.iterdir():
                if stale.name not in current:
                    stale.unlink()
        for task in plan.tasks:
            write_atomic(tasks_dir / f"{task.id}.md", task_markdown(task, plan.api_contract))
        return PLAN_FILE

    def load_plan(self, run_id: RunId) -> Plan | None:
        path = self.run_dir(run_id) / PLAN_FILE
        try:
            raw = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        try:
            return Plan.from_document(json.loads(raw))
        except json.JSONDecodeError as exc:
            raise PlanFormatError(f"{path}: invalid JSON: {exc}") from exc

    def task_file(self, run_id: RunId, task_id: str) -> str:
        return str(self.run_dir(run_id) / TASKS_DIR / f"{task_id}.md")

    def append_event(self, run_id: RunId, entry: JournalEntry) -> None:
        line = json.dumps(entry.to_document(), ensure_ascii=False)
        with (self.run_dir(run_id) / EVENTS_FILE).open("a", encoding="utf-8") as journal:
            journal.write(line + "\n")
        if self._on_event is not None:
            self._on_event(run_id, entry)

    def events(self, run_id: RunId) -> list[JournalEntry]:
        path = self.run_dir(run_id) / EVENTS_FILE
        if not path.is_file():
            return []
        lines = path.read_text(encoding="utf-8").splitlines()
        return [JournalEntry.from_document(json.loads(line)) for line in lines if line.strip()]
