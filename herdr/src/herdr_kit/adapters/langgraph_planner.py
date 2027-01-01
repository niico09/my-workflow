"""Opt-in LangGraph planning engine for ``herdr-orq plan --engine langgraph``.

Models the existing :class:`~herdr_kit.planning.application.plan_task.PlanTask` flow as an
explicit LangGraph ``StateGraph`` with persistent SQLite checkpointing
(``langgraph-checkpoint-sqlite``):

    START -> invoke_agent -> validate_plan --(valid or max attempts)--> END
                                  |
                                  +--(invalid & attempt < MAX_ATTEMPTS)--> build_repair (loops back)

Checkpoints live in ``$XDG_STATE_HOME/herdr/plan-checkpoints.sqlite`` (overridable via
``HERDR_PLAN_CHECKPOINT_DB`` or ``--checkpoint-db``). Persisted state stores only
JSON-safe, secret-redacted values so no API keys or tokens ever land in SQLite.

The agent itself is STILL invoked exclusively through the existing
:class:`~herdr_kit.shared.ports.agent_runner.AgentRunner` CLI port (Claude CLI / pi CLI
fallback); no direct paid LLM API calls are added.

When ``LANGSMITH_API_KEY`` is set, each graph execution also emits a redacted OTel trace
(root ``herdr.plan.langgraph`` + per-node child spans) to LangSmith via
:mod:`herdr_kit.adapters.langsmith_traces`; without a key it is a silent no-op.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Literal, TypedDict, cast

from herdr_kit.adapters.langsmith_traces import collect_secret_values
from herdr_kit.flow.domain.traces import SPAN_KIND, FlowTrace, SpanSpec
from herdr_kit.planning.application.plan_task import (
    MAX_ATTEMPTS,
    PlanInvalid,
    PlanOutcome,
    PlanRejectedError,
    PlanRequest,
    PlanTask,
    PreparedPlanning,
)
from herdr_kit.planning.domain.plan import Plan
from herdr_kit.shared.ports.agent_runner import AgentResult
from herdr_kit.verification.domain.secrets import redact

if TYPE_CHECKING:
    from collections.abc import Mapping

    from opentelemetry.sdk.trace.export import SpanExporter

    from herdr_kit.flow.domain.config import FlowConfig
    from herdr_kit.shared.ports.agent_runner import AgentRunner

DEFAULT_CHECKPOINT_FILENAME = "plan-checkpoints.sqlite"
CHECKPOINT_DB_ENV = "HERDR_PLAN_CHECKPOINT_DB"


class LangGraphUnavailableError(RuntimeError):
    """The optional ``langgraph`` dependency group is not installed."""


class PlanGraphState(TypedDict):
    prompt: str
    raw_text: str
    backend: str
    attempt: int
    violations: list[str]
    plan_json: str | None
    status: Literal["pending", "valid", "invalid"]
    step_history: list[str]


@dataclass(frozen=True, slots=True)
class PlanThreadInfo:
    """Summary of one checkpointed LangGraph plan thread in SQLite."""

    thread_id: str
    checkpoints: int
    status: str | None
    next_nodes: tuple[str, ...]

    def to_document(self) -> dict[str, object]:
        return {
            "thread_id": self.thread_id,
            "checkpoints": self.checkpoints,
            "status": self.status,
            "next_nodes": list(self.next_nodes),
        }


def default_checkpoint_db_path(environ: Mapping[str, str] | None = None) -> Path:
    """Resolve the default SQLite checkpoint DB path (respecting XDG_STATE_HOME)."""
    env = os.environ if environ is None else environ
    override = env.get(CHECKPOINT_DB_ENV, "").strip()
    if override:
        return Path(override).expanduser()
    state_home = env.get("XDG_STATE_HOME", "").strip()
    base = Path(state_home).expanduser() if state_home else Path.home() / ".local" / "state"
    return base / "herdr" / DEFAULT_CHECKPOINT_FILENAME


def stable_thread_id(task: str, *, ticket: str | None = None, parent_dir: str = "") -> str:
    """Stable, non-reversible thread id derived from parent, ticket and task text."""
    seed = f"{parent_dir.rstrip('/')}|{(ticket or '').strip().upper()}|{task.strip()}"
    return f"plan-{hashlib.sha256(seed.encode('utf-8')).hexdigest()[:12]}"


def _open_sqlite(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    return sqlite3.connect(str(db_path), check_same_thread=False)


def list_plan_threads(db_path: Path) -> list[PlanThreadInfo]:
    """List checkpointed plan threads stored in ``db_path`` (empty when DB is absent)."""
    if not db_path.exists():
        return []
    conn = _open_sqlite(db_path)
    try:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='checkpoints'"
        ).fetchall()
        if not rows:
            return []
        thread_rows = conn.execute(
            "SELECT thread_id, COUNT(*) FROM checkpoints GROUP BY thread_id ORDER BY thread_id"
        ).fetchall()
        try:
            from langgraph.checkpoint.sqlite import (  # noqa: PLC0415 (optional dep)
                SqliteSaver,
            )
        except ImportError as exc:
            raise LangGraphUnavailableError(
                "langgraph-checkpoint-sqlite is not installed: run `uv sync --group langgraph`"
            ) from exc
        saver = SqliteSaver(conn)
        infos: list[PlanThreadInfo] = []
        for tid, count in thread_rows:
            latest = saver.get_tuple({"configurable": {"thread_id": str(tid)}})
            status: str | None = None
            next_nodes: tuple[str, ...] = ()
            if latest is not None:
                channel_values = cast(
                    "dict[str, object]", latest.checkpoint.get("channel_values", {})
                )
                raw_status = channel_values.get("status")
                if isinstance(raw_status, str):
                    status = raw_status
                pending = latest.pending_writes
                if pending:
                    next_nodes = tuple(sorted({str(w[1]) for w in pending if len(w) > 1}))
            infos.append(
                PlanThreadInfo(
                    thread_id=str(tid),
                    checkpoints=int(count),
                    status=status,
                    next_nodes=next_nodes,
                )
            )
        return infos
    finally:
        conn.close()


def prune_plan_threads(
    db_path: Path,
    *,
    thread_id: str | None = None,
    keep_latest: int | None = None,
) -> int:
    """Delete one thread or prune older threads in ``db_path``; returns deleted count."""
    if not db_path.exists():
        return 0
    conn = _open_sqlite(db_path)
    try:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='checkpoints'"
        ).fetchall()
        if not rows:
            return 0
        try:
            from langgraph.checkpoint.sqlite import (  # noqa: PLC0415 (optional dep)
                SqliteSaver,
            )
        except ImportError as exc:
            raise LangGraphUnavailableError(
                "langgraph-checkpoint-sqlite is not installed: run `uv sync --group langgraph`"
            ) from exc
        saver = SqliteSaver(conn)
        if thread_id is not None:
            exists = conn.execute(
                "SELECT 1 FROM checkpoints WHERE thread_id = ? LIMIT 1", (thread_id,)
            ).fetchone()
            if not exists:
                return 0
            saver.delete_thread(thread_id)
            return 1

        ordered = [
            str(r[0])
            for r in conn.execute(
                "SELECT thread_id FROM checkpoints GROUP BY thread_id ORDER BY MAX(rowid) DESC"
            ).fetchall()
        ]
        keep = max(keep_latest, 0) if keep_latest is not None else 0
        to_delete = ordered[keep:]
        for tid in to_delete:
            saver.delete_thread(tid)
        return len(to_delete)
    finally:
        conn.close()


class LangGraphPlanner:
    """Opt-in LangGraph engine wrapping :class:`PlanTask` with SQLite checkpointing & traces."""

    def __init__(  # noqa: PLR0913 (engine configuration and test injection)
        self,
        base: PlanTask,
        *,
        environ: Mapping[str, str] | None = None,
        config: FlowConfig | None = None,
        exporter: SpanExporter | None = None,
        checkpoint_db: Path | None = None,
        thread_id: str | None = None,
        resume: bool = False,
    ) -> None:
        self._base = base
        self._environ = environ
        self._config = config
        self._exporter = exporter
        self._checkpoint_db = checkpoint_db
        self._thread_id = thread_id
        self._resume = resume
        self.last_thread_id: str | None = None
        self.last_steps: tuple[str, ...] = ()
        self.last_checkpoint_values: Mapping[str, object] | None = None

    @property
    def harness_id(self) -> str:
        return self._base.harness_id

    def prepare(self, request: PlanRequest) -> PreparedPlanning:
        if self._thread_id is None:
            self._thread_id = stable_thread_id(request.task, ticket=request.ticket)
        return self._base.prepare(request)

    def plan(self, request: PlanRequest, runner: AgentRunner) -> PlanOutcome:
        return self.run(self.prepare(request), runner)

    def run(  # noqa: PLR0915 (StateGraph node wiring and SQLite lifecycle)
        self, prepared: PreparedPlanning, runner: AgentRunner
    ) -> PlanOutcome:
        try:
            from langgraph.checkpoint.sqlite import (  # noqa: PLC0415 (optional dep)
                SqliteSaver,
            )
            from langgraph.graph import (  # type: ignore[import-untyped]  # noqa: PLC0415
                END,
                START,
                StateGraph,
            )
        except ImportError as exc:
            raise LangGraphUnavailableError(
                "langgraph or langgraph-checkpoint-sqlite is not installed: "
                "run `uv sync --group langgraph`"
            ) from exc

        env = os.environ if self._environ is None else self._environ
        secrets = collect_secret_values(env)

        def clean(text: str) -> str:
            return redact(text, secrets) if secrets else text

        node_spans: list[SpanSpec] = []
        run_started = datetime.now(UTC)

        def invoke_agent(state: PlanGraphState) -> dict[str, object]:
            started = datetime.now(UTC)
            attempt = state["attempt"] + 1
            result = self._base.invoke_runner(state["prompt"], prepared.explore, runner)
            ended = datetime.now(UTC)
            node_spans.append(
                SpanSpec(
                    "herdr.plan.langgraph.invoke_agent",
                    started,
                    ended,
                    {
                        SPAN_KIND: "AGENT",
                        "herdr.plan.node": "invoke_agent",
                        "herdr.plan.attempt": attempt,
                        "herdr.plan.backend": result.backend,
                    },
                )
            )
            return {
                "raw_text": clean(result.text),
                "backend": result.backend,
                "attempt": attempt,
                "step_history": [*state["step_history"], "invoke_agent"],
            }

        def validate_node(state: PlanGraphState) -> dict[str, object]:
            started = datetime.now(UTC)
            rebuilt = AgentResult(text=state["raw_text"], backend=state["backend"])
            try:
                plan = self._base.parse_and_validate(rebuilt, prepared)
            except PlanInvalid as exc:
                ended = datetime.now(UTC)
                node_spans.append(
                    SpanSpec(
                        "herdr.plan.langgraph.validate_plan",
                        started,
                        ended,
                        {
                            SPAN_KIND: "CHAIN",
                            "herdr.plan.node": "validate_plan",
                            "herdr.plan.attempt": state["attempt"],
                            "herdr.plan.valid": False,
                            "herdr.plan.violations": len(exc.violations),
                        },
                    )
                )
                return {
                    "plan_json": None,
                    "status": "invalid",
                    "violations": list(exc.violations),
                    "step_history": [*state["step_history"], "validate_plan"],
                }
            ended = datetime.now(UTC)
            node_spans.append(
                SpanSpec(
                    "herdr.plan.langgraph.validate_plan",
                    started,
                    ended,
                    {
                        SPAN_KIND: "CHAIN",
                        "herdr.plan.node": "validate_plan",
                        "herdr.plan.attempt": state["attempt"],
                        "herdr.plan.valid": True,
                        "herdr.plan.tasks": len(plan.tasks),
                    },
                )
            )
            return {
                "plan_json": json.dumps(plan.to_document(), ensure_ascii=False),
                "status": "valid",
                "violations": [],
                "step_history": [*state["step_history"], "validate_plan"],
            }

        def build_repair(state: PlanGraphState) -> dict[str, object]:
            started = datetime.now(UTC)
            repaired = self._base.build_repair_prompt(
                prepared, state["raw_text"], tuple(state["violations"])
            )
            ended = datetime.now(UTC)
            node_spans.append(
                SpanSpec(
                    "herdr.plan.langgraph.build_repair",
                    started,
                    ended,
                    {
                        SPAN_KIND: "CHAIN",
                        "herdr.plan.node": "build_repair",
                        "herdr.plan.attempt": state["attempt"],
                        "herdr.plan.violations": len(state["violations"]),
                    },
                )
            )
            return {
                "prompt": clean(repaired),
                "step_history": [*state["step_history"], "build_repair"],
            }

        def route_after_validate(state: PlanGraphState) -> Literal["repair", "done"]:
            if state["status"] == "valid" or state["attempt"] >= MAX_ATTEMPTS:
                return "done"
            return "repair"

        builder = StateGraph(PlanGraphState)
        builder.add_node("invoke_agent", invoke_agent)  # type: ignore[arg-type]
        builder.add_node("validate_plan", validate_node)  # type: ignore[arg-type]
        builder.add_node("build_repair", build_repair)  # type: ignore[arg-type]
        builder.add_edge(START, "invoke_agent")
        builder.add_edge("invoke_agent", "validate_plan")
        builder.add_conditional_edges(
            "validate_plan",
            route_after_validate,
            {"repair": "build_repair", "done": END},
        )
        builder.add_edge("build_repair", "invoke_agent")

        db_path = self._checkpoint_db or default_checkpoint_db_path(env)
        thread_id = self._thread_id or stable_thread_id(prepared.prompt, ticket=prepared.ticket)
        self.last_thread_id = thread_id

        invoke_config = {
            "configurable": {"thread_id": thread_id},
            "run_name": "herdr.plan.langgraph",
            "metadata": {
                "engine": "langgraph",
                "harness_id": self.harness_id,
                "explore": prepared.explore,
                "resume": self._resume,
            },
        }
        initial: PlanGraphState = {
            "prompt": clean(prepared.prompt),
            "raw_text": "",
            "backend": "",
            "attempt": 0,
            "violations": [],
            "plan_json": None,
            "status": "pending",
            "step_history": [],
        }

        conn = _open_sqlite(db_path)
        try:
            checkpointer = SqliteSaver(conn)
            checkpointer.setup()
            graph = builder.compile(checkpointer=checkpointer)  # type: ignore[reportUnknownMemberType]

            if self._resume:
                existing = graph.get_state(invoke_config)  # type: ignore[arg-type]
                if existing.values and not existing.next:
                    cached = cast("PlanGraphState", dict(existing.values))
                    if cached.get("status") == "valid" and cached.get("plan_json"):
                        self.last_steps = tuple(cached.get("step_history", []))
                        self.last_checkpoint_values = cast("Mapping[str, object]", cached)
                        cached_plan = Plan.from_document(json.loads(str(cached["plan_json"])))
                        return PlanOutcome(cached_plan, cached["backend"], cached["attempt"])
                graph_input: PlanGraphState | None = (
                    None if (existing.values and existing.next) else initial
                )
            else:
                checkpointer.delete_thread(thread_id)
                graph_input = initial

            final_state = cast(
                "PlanGraphState",
                graph.invoke(graph_input, config=invoke_config),  # type: ignore[arg-type]
            )
            snapshot = graph.get_state(invoke_config)  # type: ignore[arg-type]
            self.last_steps = tuple(final_state["step_history"])
            self.last_checkpoint_values = cast("Mapping[str, object]", dict(snapshot.values))
        finally:
            conn.close()

        self._emit_trace(thread_id, run_started, datetime.now(UTC), node_spans, final_state)

        if final_state["status"] == "valid" and final_state["plan_json"] is not None:
            plan = Plan.from_document(json.loads(final_state["plan_json"]))
            return PlanOutcome(plan, final_state["backend"], final_state["attempt"])
        raise PlanRejectedError(tuple(final_state["violations"]))

    def _emit_trace(
        self,
        thread_id: str,
        started: datetime,
        ended: datetime,
        node_spans: list[SpanSpec],
        final_state: PlanGraphState,
    ) -> None:
        env = os.environ if self._environ is None else self._environ
        try:
            from herdr_kit.adapters.langsmith_traces import (  # noqa: PLC0415 (optional dep)
                export_to_langsmith,
            )
            from herdr_kit.adapters.otel_traces import (  # noqa: PLC0415 (optional dep)
                TracingUnavailableError,
            )
        except ImportError:
            return
        root = SpanSpec(
            "herdr.plan.langgraph",
            started,
            ended,
            {
                SPAN_KIND: "CHAIN",
                "herdr.plan.engine": "langgraph",
                "herdr.plan.thread_id": thread_id,
                "herdr.plan.status": final_state["status"],
                "herdr.plan.attempts": final_state["attempt"],
                "herdr.plan.backend": final_state["backend"],
            },
        )
        trace = FlowTrace(thread_id, root, tuple(node_spans))
        try:
            export_to_langsmith(
                [trace],
                env,
                config=self._config,
                exporter=self._exporter,
            )
        except TracingUnavailableError:
            return
