"""The parent's goals and design principles, given to the planner in full.

``herdr-init`` indexes every parent document as a two-sentence summary, which cannot
carry a threshold or a verification command. These two documents steer how a task is
split and checked, so they are read whole when planning starts, never from the cache.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from herdr_kit.flow.domain.impossible import mask_credentials

if TYPE_CHECKING:
    from herdr_kit.planning.application.ports import ParentContext

GUIDANCE_DOCUMENTS = ("project-goals.md", "design-principles.md")
"""File names looked up directly under the parent directory."""
MAX_GUIDANCE_BYTES = 16 * 1024
"""Per document: far above a filled template, low enough to keep the prompt bounded."""


@dataclass(frozen=True, slots=True)
class GuidanceDocument:
    name: str
    text: str
    """As written, except for unmistakable credentials, which are masked."""
    truncated: bool = False


def load_guidance(context: ParentContext) -> tuple[GuidanceDocument, ...]:
    """The guidance documents the parent has; blank and missing ones are left out.

    Raises ``DocumentUnreadableError`` when one exists but cannot be read.
    """
    documents: list[GuidanceDocument] = []
    for name in GUIDANCE_DOCUMENTS:
        raw = context.read_document(name, MAX_GUIDANCE_BYTES + 1)
        if raw is None:
            continue
        truncated = len(raw.encode()) > MAX_GUIDANCE_BYTES
        text = (_whole_lines(raw) if truncated else raw).removeprefix("\ufeff").strip()
        if text:
            documents.append(GuidanceDocument(name, mask_credentials(text), truncated))
    return tuple(documents)


def _whole_lines(raw: str) -> str:
    """``raw`` within the cap, without a last line cut in half (a cut threshold misleads)."""
    capped = raw.encode()[:MAX_GUIDANCE_BYTES].decode(errors="ignore")
    head, newline, _ = capped.rpartition("\n")
    return head if newline else capped
