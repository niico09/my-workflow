"""The LLM-backed steps of herdr-init.

Each step either returns a usable answer or raises :class:`AgentRunnerError`
(:class:`AgentOutputInvalid` for an answer of the wrong shape); the use case owns the
deterministic fallback, so one failing repo or document never aborts a run.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pydantic import BaseModel, Field, ValidationError

from herdr_kit.shared.ports.agent_runner import AgentOutputInvalid, AgentRequest, ToolPolicy
from herdr_kit.workspace.application.prompts import (
    WORKSPACE_TEMPLATES,
    digest_bundle_prompt,
    digest_prompt,
    folder_summary_prompt,
    refine_prompt,
    summary_prompt,
)
from herdr_kit.workspace.domain.classification import Classification, RepoKind
from herdr_kit.workspace.domain.file_policy import SECRET_GLOBS

if TYPE_CHECKING:
    from herdr_kit.harness.domain.harness import Harness
    from herdr_kit.shared.ports.agent_runner import AgentRunner
    from herdr_kit.workspace.domain.signals import RepoSignals
    from herdr_kit.workspace.domain.stack import Commands

MAX_DIGEST_CHARS = 20_000
MAX_SUMMARY_CHARS = 500


class KindsAnswer(BaseModel):
    kinds: list[RepoKind] = Field(min_length=1)


class LlmSteps:
    def __init__(self, runner: AgentRunner, harness: Harness) -> None:
        """Raises :class:`HarnessError` when ``harness`` lacks a herdr-init template."""
        harness.require(WORKSPACE_TEMPLATES)
        self._runner = runner
        self._harness = harness

    def refine(
        self, name: str, signals: RepoSignals, classification: Classification, cwd: str
    ) -> Classification:
        """Kinds from file and dependency names only: no tools, no file content."""
        result = self._runner.run(
            AgentRequest(refine_prompt(name, signals, classification, self._harness), cwd)
        )
        try:
            answer = KindsAnswer.model_validate(result.json_payload())
        except ValidationError as exc:
            raise AgentOutputInvalid(f"{result.backend}: {exc.errors()[0]['msg']}") from exc
        kinds = tuple(k for k in RepoKind if k in answer.kinds)
        if kinds == classification.kinds:
            return classification
        before = "+".join(k.value for k in classification.kinds)
        after = "+".join(k.value for k in kinds)
        evidence = (*classification.evidence, f"llm: refined from {before} to {after}")
        return Classification(kinds, classification.confidence, evidence)

    def digest(
        self, name: str, cwd: str, classification: Classification, commands: Commands
    ) -> str:
        """A Markdown digest written by an agent exploring ``cwd`` read-only, secrets denied."""
        request = AgentRequest(
            digest_prompt(name, classification, commands, self._harness),
            cwd,
            tools=ToolPolicy.READ_ONLY,
            denied_paths=SECRET_GLOBS,
        )
        return self._digest_text(request)

    @property
    def explores_safely(self) -> bool:
        """Whether the runner can explore a repo read-only with secret paths denied."""
        return self._runner.supports_path_denies

    def digest_from_bundle(
        self,
        name: str,
        cwd: str,
        classification: Classification,
        commands: Commands,
        bundle: str,
    ) -> str:
        """A Markdown digest from a pre-filtered ``bundle`` in the prompt (no tools)."""
        prompt = digest_bundle_prompt(name, classification, commands, bundle, self._harness)
        return self._digest_text(AgentRequest(prompt, cwd))

    def _digest_text(self, request: AgentRequest) -> str:
        result = self._runner.run(request)
        text = result.text.strip()
        if not text:
            raise AgentOutputInvalid(f"{result.backend}: empty digest")
        return text[:MAX_DIGEST_CHARS] + "\n"

    def summarize(self, path: str, text: str, cwd: str) -> str:
        """A one-paragraph summary of prose ``text`` (no tools)."""
        return self._one_paragraph(summary_prompt(path, text, self._harness), cwd)

    def summarize_folder(self, path: str, bundle: str, cwd: str) -> str:
        """A one-paragraph summary of a folder from its bundle (no tools)."""
        return self._one_paragraph(folder_summary_prompt(path, bundle, self._harness), cwd)

    def _one_paragraph(self, prompt: str, cwd: str) -> str:
        result = self._runner.run(AgentRequest(prompt, cwd))
        summary = " ".join(result.text.split())
        if not summary:
            raise AgentOutputInvalid(f"{result.backend}: empty summary")
        return summary[:MAX_SUMMARY_CHARS]
