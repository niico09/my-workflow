"""plan_env_files: each allowlisted file goes from the owner's checkout to the worktree."""

from __future__ import annotations

import pytest

from herdr_kit.flow.domain.copy_files import EnvCopy
from herdr_kit.verification.domain.env import EnvFile, EnvPlanError, plan_env_files
from herdr_kit.verification.domain.integration import DevRepo, RepoIntegration

BE = RepoIntegration(DevRepo("acme-be", "/w/Acme-be", "main"), "/run/integ/acme-be", None, ())
FE = RepoIntegration(DevRepo("acme-fe", "/w/Acme-fe", "main"), "/run/integ/acme-fe", None, ())


def test_each_copy_goes_from_the_checkout_to_the_same_path_in_the_worktree() -> None:
    copies = (
        EnvCopy("acme-be", "Acme-be/db/.env", "db/.env"),
        EnvCopy("acme-fe", "Acme-fe/.env", ".env"),
    )

    assert plan_env_files(copies, (BE, FE)) == (
        EnvFile("Acme-be/db/.env", "/w/Acme-be/db/.env", "/run/integ/acme-be/db/.env"),
        EnvFile("Acme-fe/.env", "/w/Acme-fe/.env", "/run/integ/acme-fe/.env"),
    )


def test_a_copy_for_a_repo_without_worktree_is_refused() -> None:
    with pytest.raises(EnvPlanError, match=r"Acme-fe/\.env: acme-fe has no integration worktree"):
        plan_env_files((EnvCopy("acme-fe", "Acme-fe/.env", ".env"),), (BE,))
