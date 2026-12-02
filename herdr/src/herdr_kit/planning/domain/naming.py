"""How a planned task's flow is named: its branch and its agents' suffix.

Branches stay descriptive (``acme-123-add-favorites``); herdr agent names do not use
them. Each task's flow is armed with a short agent suffix instead
(``herdr-flow arm --agent-suffix``): ``<stem><task id without dashes>``, where the stem
is the ticket number (``ACME-123`` -> ``123``) or, without a ticket, a fixed-length
token of the run (:data:`RUN_TOKEN_LEN` characters). Deterministic: a resumed run
derives the same suffixes.
"""

from __future__ import annotations

import re

MAX_BRANCH = 60
"""Git sanity bound on a branch name (prefix included)."""
RUN_TOKEN_LEN = 6
"""Length of the run token that stands in for a ticket number."""
_RUN_TOKEN = re.compile(rf"^[a-z0-9]{{{RUN_TOKEN_LEN}}}$")
_TICKET_NUMBER = re.compile(r"^[A-Za-z][A-Za-z0-9]*-(?P<number>\d+)$")


def ticket_number(ticket: str) -> str:
    """``123`` for ``ACME-123``.

    Raises:
        ValueError: ``ticket`` is not ``KEY-123``.
    """
    match = _TICKET_NUMBER.match(ticket.strip())
    if match is None:
        raise ValueError(f"ticket {ticket!r} is not of the form KEY-123")
    return match.group("number")


def suffix_stem(ticket: str | None, run_token: str) -> str:
    """The ticket number, or ``run_token`` without a ticket.

    Raises:
        ValueError: a malformed ticket, or a run token that is not
            :data:`RUN_TOKEN_LEN` lowercase alphanumerics.
    """
    if ticket is not None:
        return ticket_number(ticket)
    if not _RUN_TOKEN.match(run_token):
        raise ValueError(f"run token {run_token!r} must be {RUN_TOKEN_LEN} lowercase alphanumerics")
    return run_token


def placeholder_stem(ticket: str | None) -> str:
    """The stem a plan is validated with before its run token exists: the ticket
    number, or a run token of full length (every real token has that length)."""
    return suffix_stem(ticket, "0" * RUN_TOKEN_LEN)


def agent_suffix(stem: str, task_id: str) -> str:
    """``<stem><task id without dashes>``; e.g. ``123`` + ``t1`` -> ``123t1``."""
    return stem + task_id.replace("-", "")
