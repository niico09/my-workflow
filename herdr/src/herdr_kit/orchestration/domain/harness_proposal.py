"""The pure half of ``herdr-orq propose``: which templates a failure group may rewrite,
the meta-prompt that asks an LLM to rewrite them, the validation of its answer, and the
candidate's version.

The meta-prompt lives here, in code, and not in the harness: a candidate harness must
not be able to change how candidates are made. Review gates and control signals are
never evolvable (a candidate that relaxed what the reviewers check would "improve" its
failure rates by cheating), so :data:`EVOLVABLE` names only the prompts that do the work.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from types import MappingProxyType
from typing import TYPE_CHECKING, cast

from herdr_kit.flow.domain.impossible import mask_secrets
from herdr_kit.harness.domain.harness import HarnessError, Template
from herdr_kit.orchestration.domain.failure_mining import FailureKind

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from herdr_kit.orchestration.domain.failure_mining import HarnessFailures

IMPOSSIBLE_MAX_FILES = 5
IMPOSSIBLE_MAX_CHARS = 2000
_IMPOSSIBLE_DIR = "IMPOSSIBLE"
_KEY_SHOWN = 80
_TRAILING_NUMBER = re.compile(r"^(?P<head>.*?)(?P<number>\d+)$")

EVOLVABLE: Mapping[FailureKind, tuple[str, ...]] = MappingProxyType(
    {
        FailureKind.PLANNING_FAILED: ("planning.plan", "planning.repair"),
        FailureKind.FIRST_REVIEW_FAILED: ("flow.developer_contract", "flow.findings"),
        FailureKind.CAPPED: ("flow.findings", "flow.developer_contract"),
        FailureKind.VERIFICATION_FAILED: (
            "verification.brief",
            "verification.guard_rules",
            "verification.e2e_agent",
            "verification.e2e_repair",
        ),
    }
)
"""Failure kind -> the templates a proposal may rewrite for it. Nothing else is evolvable."""

_TARGET_KIND_ORDER = (
    FailureKind.PLANNING_FAILED,
    FailureKind.VERIFICATION_FAILED,
    FailureKind.FIRST_REVIEW_FAILED,
    FailureKind.CAPPED,
)


class ProposalError(ValueError):
    """The LLM's answer cannot become a harness. The message names the key at fault and
    never echoes prompt or template text."""


@dataclass(frozen=True, slots=True)
class TargetTemplate:
    """A template the proposal may rewrite: its current text and its exact placeholders."""

    key: str
    text: str
    placeholders: frozenset[str]


@dataclass(frozen=True, slots=True)
class ImpossibleExcerpt:
    """The masked, truncated text of one ``IMPOSSIBLE/<task>.md`` a capped task left."""

    locator: str
    text: str

    @classmethod
    def of(cls, locator: str, raw: str) -> ImpossibleExcerpt:
        return cls(mask_secrets(locator), mask_secrets(raw)[:IMPOSSIBLE_MAX_CHARS])


@dataclass(frozen=True, slots=True)
class HarnessProposal:
    """Validated new texts (only the templates that changed) and the LLM's reasons."""

    templates: Mapping[str, str]
    rationale: str


def target_keys(group: HarnessFailures) -> tuple[str, ...]:
    """The evolvable templates of every failure kind the group counted, deduplicated."""
    kinds = {failure.kind for failure in group.failures}
    keys = (key for kind in _TARGET_KIND_ORDER if kind in kinds for key in EVOLVABLE[kind])
    return tuple(dict.fromkeys(keys))


def impossible_locators(group: HarnessFailures) -> tuple[str, ...]:
    """The distinct ``IMPOSSIBLE/<task>.md`` paths the group's capped tasks point to, at
    most :data:`IMPOSSIBLE_MAX_FILES`, in the group's order."""
    found = (
        failure.locator
        for failure in group.failures
        if failure.kind is FailureKind.CAPPED and _is_impossible_file(failure.locator)
    )
    return tuple(dict.fromkeys(found))[:IMPOSSIBLE_MAX_FILES]


def build_proposal_prompt(
    group: HarnessFailures,
    targets: Sequence[TargetTemplate],
    excerpts: Sequence[ImpossibleExcerpt],
) -> str:
    """The meta-prompt: failure report, IMPOSSIBLE excerpts, target templates, the rules."""
    sections = [
        "You improve the prompt templates of a coding-agent harness from its measured "
        "failures. Rewrite only the templates listed below, so the failures reported "
        "here happen less often.",
        "Rules:",
        "- Reply with one JSON object and nothing else: "
        '{"templates": {"<key>": "<new text>"}, "rationale": "<why>"}. Include only the '
        "templates you change, by their exact key.",
        "- Keep every $placeholder of a template exactly: the same names, none added, "
        "none removed. Write $$ for a literal dollar sign.",
        "- You must not change what the review gates check: do not tell the agents to "
        "skip, weaken or game reviews, tests, verification or caps.",
        "## Failure report (identifiers, paths and counts)",
        json.dumps(group.to_document(), indent=1, ensure_ascii=False),
    ]
    for excerpt in excerpts:
        sections += [
            f"## Why a task was capped: {excerpt.locator}",
            f"<<<IMPOSSIBLE\n{excerpt.text}\nIMPOSSIBLE>>>",
        ]
    for target in targets:
        placeholders = json.dumps(sorted(target.placeholders))
        sections += [
            f"## Template {target.key} (placeholders: {placeholders})",
            f"<<<TEMPLATE\n{target.text}\nTEMPLATE>>>",
        ]
    return "\n\n".join(sections)


def parse_proposal(payload: object, targets: Sequence[TargetTemplate]) -> HarnessProposal:
    """Validate the LLM's parsed answer against the targets.

    Raises:
        ProposalError: not the expected object, a key outside the targets, a template
            whose placeholders differ from the current ones, or nothing changed.
    """
    by_key = {target.key: target for target in targets}
    templates, rationale = _shape(payload)
    changed: dict[str, str] = {}
    for key, text in templates.items():
        target = by_key.get(key)
        if target is None:
            raise ProposalError(f"proposal: {_shown(key)} is not a template it may change")
        try:
            Template(key, text, target.placeholders)
        except HarnessError as exc:
            raise ProposalError(f"proposal: {exc}") from None
        if text != target.text:
            changed[key] = text
    if not changed:
        raise ProposalError("proposal: the answer changes no template")
    return HarnessProposal(MappingProxyType(changed), rationale)


def bump_version(version: str) -> str:
    """Increment a trailing integer (``1`` -> ``2``, ``1.4`` -> ``1.5``), else append ``.1``."""
    match = _TRAILING_NUMBER.match(version)
    if match is None:
        return f"{version}.1"
    return f"{match.group('head')}{int(match.group('number')) + 1}"


def _shape(payload: object) -> tuple[dict[str, str], str]:
    expected = ProposalError(
        'proposal: the answer must be a JSON object {"templates": {key: text, ...}, '
        '"rationale": text} with at least one template'
    )
    if not isinstance(payload, dict):
        raise expected
    document = cast("dict[str, object]", payload)
    templates = document.get("templates")
    rationale = document.get("rationale")
    if not isinstance(templates, dict) or not templates or not isinstance(rationale, str):
        raise expected
    items = cast("dict[object, object]", templates)
    if not all(isinstance(k, str) and isinstance(v, str) for k, v in items.items()):
        raise expected
    return cast("dict[str, str]", items), rationale


def _shown(key: str) -> str:
    return repr(mask_secrets(key)[:_KEY_SHOWN])


def _is_impossible_file(locator: str) -> bool:
    path = PurePosixPath(locator)
    return path.suffix == ".md" and path.parent.name == _IMPOSSIBLE_DIR
