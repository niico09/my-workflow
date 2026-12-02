"""An :class:`AgentRunner` decorator that falls back to a second backend on quota.

Only :class:`AgentQuotaExceeded` from the primary triggers the switch: an exhausted
quota will not come back within a run, while any other failure (overload, bad output,
missing binary) is something the caller must see. Once switched the decorator stays
on the secondary for its whole lifetime, so one run never alternates backends, and it
announces the switch exactly once through ``on_switch`` (to tell the user and persist
it in run state).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from herdr_kit.shared.ports.agent_runner import AgentQuotaExceeded

if TYPE_CHECKING:
    from collections.abc import Callable

    from herdr_kit.shared.ports.agent_runner import AgentRequest, AgentResult, AgentRunner


@dataclass(frozen=True, slots=True)
class BackendSwitch:
    """The fallback event: which backend gave up, which took over, and why."""

    from_backend: str
    to_backend: str
    reason: str


class FallbackRunner:
    def __init__(
        self,
        primary: AgentRunner,
        secondary: AgentRunner,
        on_switch: Callable[[BackendSwitch], None] | None = None,
        *,
        switched: bool = False,
    ) -> None:
        """``switched`` starts on the secondary, for a run that fell back before (a
        resumed run stays on the backend it switched to)."""
        self._primary = primary
        self._secondary = secondary
        self._on_switch = on_switch
        self._switched = switched

    @property
    def backend(self) -> str:
        """The backend that answers the next request."""
        return self._active.backend

    @property
    def supports_path_denies(self) -> bool:
        """The capability of the backend that answers the next request."""
        return self._active.supports_path_denies

    @property
    def switched(self) -> bool:
        return self._switched

    @property
    def _active(self) -> AgentRunner:
        return self._secondary if self._switched else self._primary

    def run(self, request: AgentRequest) -> AgentResult:
        if self._switched:
            return self._secondary.run(request)
        try:
            return self._primary.run(request)
        except AgentQuotaExceeded as exc:
            self._switched = True
            if self._on_switch is not None:
                self._on_switch(
                    BackendSwitch(self._primary.backend, self._secondary.backend, str(exc))
                )
        return self._secondary.run(request)
