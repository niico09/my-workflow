"""``runs/<id>/IMPOSSIBLE/<task>.md``: a task whose flow hit its round cap.

Same idea as the flow's own ``IMPOSSIBLE.md``: enough to try the task again later (which
task, its brief, the acceptance checks that were the target, where the flow keeps its
detail). Metadata and plan text only, never agent output; secrets are masked.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from herdr_kit.flow.domain.impossible import mask_secrets

if TYPE_CHECKING:
    from herdr_kit.planning.domain.plan import PlannedTask


def render_task_impossible(  # noqa: PLR0913
    *,
    run_id: str,
    task_id: str,
    task: PlannedTask | None,
    flow_key: str,
    round_number: int,
    task_file: str,
    at: str,
) -> str:
    """The markdown for one capped task (``task`` is ``None`` when the plan lost it)."""
    title = task.title if task else "(la tarea ya no está en el plan)"
    acceptance = [f"  - {item}" for item in task.acceptance] if task else []
    lines = [
        f"# IMPOSSIBLE: tarea {task_id} de la corrida {run_id} llegó al tope de rondas",
        "",
        f"- Cuándo: {at}",
        f"- Tarea: {task_id}: {title}",
        f"- Flow: {flow_key} (ronda {round_number} al llegar al tope)",
        f"- Brief que recibió el developer: {task_file}",
        "",
        "## Qué check no cerró",
        "",
        "- Los gates siguieron con hallazgos al final de la última ronda permitida.",
        "- Criterios de aceptación de la tarea:",
        *(acceptance or ["  - (el plan no define ninguno)"]),
        "",
        "## Dónde mirar",
        "",
        f"- Detalle del flow (gates, hallazgos por nombre): $XDG_STATE_HOME/herdr/flow/{flow_key}/"
        "IMPOSSIBLE.md (por defecto ~/.local/state/herdr/flow/...)",
        f"- `herdr-orq show {run_id}` y `herdr-orq report {run_id}`",
        "",
        "## Para reintentar",
        "",
        f"- Decidí sobre el flow y corré `herdr-orq resume {run_id}`, o rehacé la tarea con un "
        "brief más chico / un modelo nuevo.",
        "",
    ]
    return mask_secrets("\n".join(lines))
