"""An :class:`AgentRunner` decorator that reports every answered call.

The caller learns what each call used (backend, model, tokens, cost when the backend
says) without the code that asks the agent knowing anything about journals. A failed
call raises as it would undecorated and is not reported: there is no usage to report.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

    from herdr_kit.shared.ports.agent_runner import AgentRequest, AgentResult, AgentRunner


class RecordingRunner:
    def __init__(self, inner: AgentRunner, on_result: Callable[[AgentResult], None]) -> None:
        self._inner = inner
        self._on_result = on_result

    @property
    def backend(self) -> str:
        return self._inner.backend

    @property
    def supports_path_denies(self) -> bool:
        return self._inner.supports_path_denies

    def run(self, request: AgentRequest) -> AgentResult:
        result = self._inner.run(request)
        self._on_result(result)
        return result
