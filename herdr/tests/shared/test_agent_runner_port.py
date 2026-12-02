"""The agent runner port's value objects: request invariants and JSON answers."""

from __future__ import annotations

import pytest

from herdr_kit.shared.ports.agent_runner import AgentOutputInvalid, AgentRequest, AgentResult


def test_a_blank_prompt_is_rejected() -> None:
    with pytest.raises(ValueError, match="blank"):
        AgentRequest(prompt="  \n", cwd="/repo")


@pytest.mark.parametrize(
    "text",
    [
        '{"kinds": ["backend"]}',
        '```json\n{"kinds": ["backend"]}\n```',
        '\n```\n{"kinds": ["backend"]}\n```\n',
    ],
)
def test_json_payload_accepts_bare_or_fenced_json(text: str) -> None:
    assert AgentResult(text=text, backend="claude").json_payload() == {"kinds": ["backend"]}


def test_json_payload_names_the_backend_when_the_answer_is_prose() -> None:
    with pytest.raises(AgentOutputInvalid, match=r"^pi: answer is not JSON"):
        AgentResult(text="Sure! Here it is", backend="pi").json_payload()
