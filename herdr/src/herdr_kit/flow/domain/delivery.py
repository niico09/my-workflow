"""Hard checks on what a flow delivers (rules that used to live only in prompts).

Three rules, all enforced in code with an error that says what to run:

* the flow's branch carries the card key of the repo (``commit_key_prefix``);
* a delivered PR is ``OPEN``: ``herdr-flow`` never merges, so a PR that is already
  merged was not delivered by the flow unless the owner says so
  (``herdr-flow accept-delivery``);
* the PR title carries that key.

Pure functions: the caller does the ``gh`` reads and hands over what it saw.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class DeliveryIssue:
    """Why a discovered PR does not count as the flow's delivery yet."""

    code: str
    """``merged``, ``closed``, ``title`` or ``unreadable``."""
    message: str
    """What is wrong and the command that fixes it."""
    notify: bool = True
    """Whether the owner should be told (a transient ``gh`` failure is retried silently)."""


def branch_key_message(repo: str, branch: str, prefix: str) -> str:
    """The refusal for ``arm`` on a branch that does not carry the repo's card key."""
    sample = f"{prefix.lower()}-45-login"
    return (
        f"la rama {branch!r} no tiene la key {prefix}-<número> que pide el repo {repo!r} "
        f"(commit_key_prefix {prefix}). No se aplicó nada. Armá con una rama tipo "
        f"'{repo}@{sample}', o corré `herdr-orq plan --ticket {prefix}-45`, que prefija "
        "las ramas sola."
    )


def key_in_title(title: str, key: str) -> bool:
    """Whether ``key`` (``ACME-45``) appears in ``title`` as a whole token (not ``ACME-450``)."""
    return re.search(rf"(?<![A-Za-z0-9]){re.escape(key)}(?!\d)", title, re.IGNORECASE) is not None


@dataclass(frozen=True, slots=True)
class ObservedPr:
    """What ``gh`` said about the PR a flow found."""

    url: str
    state: str
    """``OPEN``, ``CLOSED`` or ``MERGED``."""
    title: str | None
    """``None`` when it could not be read."""


def check_delivery(
    flow: str, pr: ObservedPr, key: str | None, accepted_url: str | None
) -> DeliveryIssue | None:
    """``None`` when the PR counts as a delivery, else the first problem found.

    ``key`` is the card key the repo expects (``None`` when it configures none, then
    the title is not checked); ``accepted_url`` is the PR the owner confirmed.
    """
    if accepted_url == pr.url:
        return None
    return _state_issue(flow, pr) or _title_issue(pr, key)


def _state_issue(flow: str, pr: ObservedPr) -> DeliveryIssue | None:
    if pr.state == "MERGED":
        return DeliveryIssue(
            "merged",
            f"El PR {pr.url} está MERGED y herdr-flow no mergea. Si no lo mergeaste vos, no lo "
            "tomes como entrega: revertí y abrí un PR OPEN. Si el merge fue tuyo, confirmalo "
            f"con: herdr-flow accept-delivery {flow}",
        )
    if pr.state == "CLOSED":
        return DeliveryIssue(
            "closed",
            f"El PR {pr.url} está CLOSED sin mergear. Reabrilo con: gh pr reopen {pr.url} "
            "(o abrí uno nuevo desde la misma rama); herdr-flow lo toma solo.",
        )
    return None


def _title_issue(pr: ObservedPr, key: str | None) -> DeliveryIssue | None:
    if key is None:
        return None
    if pr.title is None:
        return DeliveryIssue(
            "unreadable",
            f"No pude leer el título de {pr.url} con gh (¿sesión vencida? probá: gh auth status). "
            "Reintento solo en el próximo ciclo.",
            notify=False,
        )
    if not key_in_title(pr.title, key):
        return DeliveryIssue(
            "title",
            f"El PR {pr.url} no tiene {key} en el título. Corregilo con: "
            f'gh pr edit {pr.url} --title "{key}: <resumen>". No lo mergees todavía; cuando el '
            "título esté bien herdr-flow lo toma solo.",
        )
    return None
