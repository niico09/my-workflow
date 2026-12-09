"""The append-only journal of a run (``events.jsonl``): what happened and when.

Every entry is ``{at, kind, detail}``; ``detail`` maps strings to strings. A key is left
out when its value is unknown (never written as ``0`` or an empty string). The kinds:

* ``created``, ``transition`` (``from``, ``to``), ``stopped``, ``holder_interrupted``;
* planning: ``plan_attempts`` (``attempts``, ``backend``, ``repaired`` yes/no),
  ``planning_failed`` (``error``, and ``attempts`` when both answers were invalid),
  ``backend_switch`` (``from``, ``to``, ``reason``);
* dispatch: ``task_status`` (``task``, ``from``, ``to``, ``pr_url``, ``detail``),
  ``task_round`` (``task``, ``round``, ``from`` the previous round or ``-``, ``state``
  developing/pr_open/capped, ``final`` yes when the flow ended), ``repoll``,
  ``impossible`` (``task``, ``path`` of the ``IMPOSSIBLE/<task>.md`` a capped task left);
* verification: ``verification_started``, ``integration_ref``, ``integration_failed``
  (``cause`` conflict/refused/error, ``repo``, ``branch``/``task``/``pr``/``files``,
  ``detail``), ``env_files``, ``e2e_result`` (``first_run``, ``first_exit_code``,
  ``repair`` not_needed/not_run/blocked/passed/failed, ``repair_exit_code``, ``final``),
  ``guard``, ``verification`` (``verdict``, ``report``);
* any agent: ``agent_call`` (``role`` planner/e2e_brief/e2e_draft/e2e_repair, ``backend``,
  ``harness`` (``<name>@<version>+<digest>``) on journals written since it existed, and
  ``model``, ``input_tokens``, ``output_tokens``, ``cost_usd`` only when the backend
  reported them).

``herdr-orq report`` reads all of these and falls back to inference on journals written
before an event existed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Mapping

    from herdr_kit.shared.ports.agent_runner import AgentResult


@dataclass(frozen=True, slots=True)
class JournalEntry:
    at: str
    """ISO 8601 timestamp."""
    kind: str
    """``created``, ``transition``, ``backend_switch``, ``planning_failed``..."""
    detail: Mapping[str, str] = field(default_factory=dict[str, str])

    def to_document(self) -> dict[str, object]:
        return {"at": self.at, "kind": self.kind, "detail": dict(self.detail)}

    @classmethod
    def from_document(cls, document: object) -> JournalEntry:
        """Raises :class:`ValueError` for anything but a journal entry."""
        if not isinstance(document, dict):
            raise ValueError("a journal entry must be an object")
        entry = cast("dict[str, object]", document)
        at, kind, detail = entry.get("at"), entry.get("kind"), entry.get("detail", {})
        if not isinstance(at, str) or not isinstance(kind, str) or not isinstance(detail, dict):
            raise ValueError(f"invalid journal entry: {entry!r}")
        return cls(
            at, kind, {str(k): str(v) for k, v in cast("dict[object, object]", detail).items()}
        )


def agent_call_detail(role: str, result: AgentResult, harness: str | None = None) -> dict[str, str]:
    """The ``agent_call`` journal detail of one answered call.

    ``role`` and ``backend`` always; ``harness`` (the id of the harness whose prompt was
    sent) when the caller knows it; ``model``, ``input_tokens``, ``output_tokens`` and
    ``cost_usd`` only when the backend reported them (absent means unknown, never zero).
    """
    detail = {"role": role, "backend": result.backend}
    if harness:
        detail["harness"] = harness
    optional = {
        "model": result.model,
        "input_tokens": result.usage.input_tokens,
        "output_tokens": result.usage.output_tokens,
        "cost_usd": result.usage.cost_usd,
    }
    detail.update({key: str(value) for key, value in optional.items() if value is not None})
    return detail
