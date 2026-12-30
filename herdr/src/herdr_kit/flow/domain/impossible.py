"""``IMPOSSIBLE.md``: what a flow could not close at its round cap, for a later re-run.

Written locally next to the flow's state (never inside a product repo): which task, which
check did not close and where to look, so the task can be tried again when a better model
or a better brief exists. It holds metadata and file *names* only: no prompts, no diffs,
no finding bodies. :func:`mask_secrets` still scrubs whatever is rendered.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

MASK = "***"

_ASSIGNMENT = re.compile(
    r"(?i)\b([A-Z0-9_]*(?:TOKEN|SECRET|PASSWORD|PASSWD|API[_-]?KEY|PRIVATE[_-]?KEY|AUTH)"
    r"[A-Z0-9_]*)\s*[=:]\s*\S+"
)
_ENV_CREDENTIAL = re.compile(
    r"\b([A-Z0-9_]*(?:TOKEN|SECRET|PASSWORD|PASSWD|API_KEY|PRIVATE_KEY))=(?![$<\"']*[$<])\S{6,}"
)
_KNOWN_TOKENS = re.compile(
    r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9_-]{16,}"
    r"|xox[abprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16})\b"
)
_PRIVATE_KEY = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)"
)
_OPAQUE = re.compile(r"\b(?=[A-Za-z0-9+/]*\d)(?=[A-Za-z0-9+/]*[A-Za-z])[A-Za-z0-9+/]{32,}={0,2}")


def mask_secrets(text: str) -> str:
    """Replace credential-looking strings (``KEY=value``, known token shapes, private keys,
    long opaque tokens) with ``***``. Heuristic on purpose: it errs towards masking."""
    text = _PRIVATE_KEY.sub(MASK, text)
    text = _ASSIGNMENT.sub(rf"\1={MASK}", text)
    text = _KNOWN_TOKENS.sub(MASK, text)
    return _OPAQUE.sub(lambda match: _mask_opaque(match, text), text)


def mask_credentials(text: str) -> str:
    """Replace only unmistakable credentials: known token shapes, private keys and
    ``API_TOKEN=value`` assignments. For text a model must copy as written, where
    :func:`mask_secrets` would also hide long paths, thresholds and harmless variables."""
    text = _PRIVATE_KEY.sub(MASK, text)
    text = _ENV_CREDENTIAL.sub(rf"\1={MASK}", text)
    return _KNOWN_TOKENS.sub(MASK, text)


def _mask_opaque(match: re.Match[str], text: str) -> str:
    """Mask an opaque run, except the ordinary segments of a path.

    A run right after ``/`` is part of a path (``/home/user1/projects/...``): only its
    segments that are opaque on their own are masked. Elsewhere a ``/`` is base64 and
    the whole run is masked.
    """
    if match.start() == 0 or text[match.start() - 1] != "/":
        return MASK
    return "/".join(
        MASK if _OPAQUE.fullmatch(segment) else segment for segment in match[0].split("/")
    )


@dataclass(frozen=True, slots=True)
class CapReport:
    """What a flow knows when it hits its round cap."""

    key: str
    repo: str
    round: int
    max_rounds: int
    at: str
    """ISO 8601 timestamp."""
    diff_hash: str | None
    verdicts: tuple[tuple[str, str | None], ...]
    """``(gate role, pass|fail|None)`` for the last processed diff."""
    pending: tuple[str, ...]
    """File names (never contents) of the findings still in the inbox."""
    task_path: str | None
    inbox: str
    archive: str
    watch_log: str


def _verdict(value: str | None) -> str:
    return value if value is not None else "sin veredicto"


def render_impossible(report: CapReport) -> str:
    """The markdown for ``<state>/<key>/IMPOSSIBLE.md`` (secrets masked)."""
    diff = report.diff_hash or "ninguno procesado"
    gates = [f"  - {role}: {_verdict(verdict)}" for role, verdict in report.verdicts] or [
        "  - (el repo no tiene gates)"
    ]
    findings = [f"  - {name}" for name in report.pending] or ["  - (ninguno)"]
    brief = report.task_path or "armado sin --task-file: no hay brief guardado"
    lines = [
        f"# IMPOSSIBLE: {report.key} no cerró en {report.round}/{report.max_rounds} rondas",
        "",
        f"- Cuándo: {report.at}",
        f"- Flow: {report.key} (repo {report.repo})",
        "- Estado: tope de rondas. herdr-flow no manda ningún prompt más; decide una persona.",
        "",
        "## Tarea",
        "",
        f"- Brief que recibió el developer: {brief}",
        "",
        "## Qué check no cerró",
        "",
        f"- Diff revisado en la última ronda: {diff}",
        "- Veredictos de los gates sobre ese diff:",
        *gates,
        f"- Hallazgos sin resolver: {len(report.pending)} (solo nombres; texto en el inbox)",
        *findings,
        "",
        "## Dónde mirar",
        "",
        f"- Inbox: {report.inbox}",
        f"- Archivo de rondas anteriores: {report.archive}",
        f"- Log del watcher: {report.watch_log}",
        "",
        "## Para reintentar",
        "",
        f"- `herdr-flow reset {report.key}` vuelve a la ronda 0 y archiva el inbox.",
        "- Re-correr con un modelo nuevo o un brief más chico; este archivo no se commitea.",
        "",
    ]
    return mask_secrets("\n".join(lines))
