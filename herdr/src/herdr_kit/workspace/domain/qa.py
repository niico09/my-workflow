"""QA harness detection: a repo that drives QA runs against other repos.

A QA harness (e.g. a ``qa-lab``) is tooling, not application code: it has something
that brings a client's stack up (``scripts/client-up.sh`` or ``manifests/<client>.json``)
together with QA playbooks (``agents/qa-tester.md`` or ``templates/findings.md``). Both
halves are required, so a lone ``scripts/`` folder never makes a repo a QA harness.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from herdr_kit.workspace.domain.signals import RepoSignals

UP_SCRIPT = "scripts/client-up.sh"
_CLIENT_MANIFEST = re.compile(r"^manifests/[^/]+\.json$")
_PLAYBOOKS = ("agents/qa-tester.md", "templates/findings.md")


@dataclass(frozen=True, slots=True)
class QaHarness:
    """What an E2E step needs to drive the harness; paths are repo-relative POSIX."""

    manifests: tuple[str, ...]
    """Client manifests, sorted."""
    up_script: str | None
    """The script that brings a client's stack up, when there is one."""


def _launchers(signals: RepoSignals) -> QaHarness:
    manifests = tuple(sorted(p for p in signals.files if _CLIENT_MANIFEST.match(p)))
    return QaHarness(manifests, UP_SCRIPT if signals.has(UP_SCRIPT) else None)


def _playbooks(signals: RepoSignals) -> tuple[str, ...]:
    return tuple(p for p in _PLAYBOOKS if signals.has(p))


def detect_qa_harness(signals: RepoSignals) -> QaHarness | None:
    """The harness metadata, ``None`` unless both a launcher and a playbook are present."""
    harness = _launchers(signals)
    has_launcher = bool(harness.manifests) or harness.up_script is not None
    return harness if has_launcher and _playbooks(signals) else None


def qa_marker_files(signals: RepoSignals) -> tuple[str, ...]:
    """The files that make the repo a QA harness (launchers, then playbooks), or ``()``."""
    harness = detect_qa_harness(signals)
    if harness is None:
        return ()
    launchers = (*harness.manifests, *((harness.up_script,) if harness.up_script else ()))
    return (*launchers, *_playbooks(signals))
