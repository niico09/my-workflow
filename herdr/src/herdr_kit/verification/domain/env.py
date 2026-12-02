"""The env files a verification installs into its integration worktrees.

The allowlist (``parents.<p>.verification.copy_files``) names files of the owner's
development repos; each goes to the same path in that repo's integration worktree.
Only paths are planned here: contents are an adapter's business, and never logged.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

    from herdr_kit.flow.domain.copy_files import EnvCopy
    from herdr_kit.verification.domain.integration import RepoIntegration


class EnvPlanError(Exception):
    """An allowlisted file belongs to a repo the run has no integration worktree for."""


@dataclass(frozen=True, slots=True)
class EnvFile:
    path: str
    """As allowlisted, relative to the parent (``Acme-fe/.env``): the name reports use."""
    source: str
    """In the owner's checkout."""
    target: str
    """In the integration worktree."""


def plan_env_files(
    copies: Sequence[EnvCopy], integrations: Sequence[RepoIntegration]
) -> tuple[EnvFile, ...]:
    """Where each allowlisted file comes from and goes to.

    Raises:
        EnvPlanError: a file's repo has no integration worktree in this run.
    """
    by_repo = {i.repo.key: i for i in integrations}
    files: list[EnvFile] = []
    for copy in copies:
        integration = by_repo.get(copy.repo)
        if integration is None:
            raise EnvPlanError(f"{copy.path}: {copy.repo} has no integration worktree")
        files.append(
            EnvFile(
                copy.path,
                str(PurePosixPath(integration.repo.checkout) / copy.in_repo),
                str(PurePosixPath(integration.worktree) / copy.in_repo),
            )
        )
    return tuple(files)
