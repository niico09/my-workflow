"""How agent CLI adapters turn a failed run into a typed :class:`AgentRunnerError`.

Quota rule (shared by every backend):

* HTTP status ``429`` reported by the backend -> :class:`AgentQuotaExceeded`;
* otherwise the failure text matches a quota/usage/rate-limit phrase **and** no
  overload phrase -> :class:`AgentQuotaExceeded`;
* everything else, overload included (``529``/``503``/"overloaded"), is a plain
  :class:`AgentRunnerError`: overload is transient and must not trigger a fallback that
  stays switched for the rest of a run.

Verified: the field names of Claude's success envelope (``is_error``, ``subtype``,
``api_error_status``, ``result``) come from a recorded run. Assumed (never observed
live, see the synthetic fixtures): the exact wording of quota messages and that pi
reports provider errors as an assistant message with ``stopReason: "error"``.
"""

from __future__ import annotations

import re

from herdr_kit.shared.ports.agent_runner import AgentQuotaExceeded, AgentRunnerError

HTTP_TOO_MANY_REQUESTS = 429
_QUOTA = re.compile(
    r"usage limit|rate[ _-]?limit|hit your (usage )?limit|limit reached|quota|"
    r"too many requests|\b429\b",
    re.IGNORECASE,
)
_TRANSIENT = re.compile(r"overloaded|\b529\b|\b503\b", re.IGNORECASE)
_MAX_DETAIL = 500


def is_quota_failure(detail: str, status: int | None = None) -> bool:
    if status == HTTP_TOO_MANY_REQUESTS:
        return True
    return bool(_QUOTA.search(detail)) and not _TRANSIENT.search(detail)


def agent_failure(backend: str, detail: str, status: int | None = None) -> AgentRunnerError:
    """The typed error for a failed run of ``backend`` (``detail`` is truncated)."""
    text = detail.strip() or "failed without a message"
    if len(text) > _MAX_DETAIL:
        text = text[:_MAX_DETAIL] + "..."
    message = f"{backend}: {text}"
    if is_quota_failure(text, status):
        return AgentQuotaExceeded(message)
    return AgentRunnerError(message)
