"""The repos a plan may target, with the herdr-flow names a task there would use.

A target joins the parent manifest (what the repo is) with herdr-flow's config (which
agents drive it, which commit key prefix it uses). A repo the config does not know yet
gets the names ``herdr-init --register`` would give it, so a plan is validated against
the agent names its flows will really have.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, cast

from herdr_kit.flow.domain.flow_key import branch_budget, slugify
from herdr_kit.workspace.domain.registration import repo_defaults, side_of

if TYPE_CHECKING:
    from herdr_kit.flow.domain.config import FlowConfig
    from herdr_kit.workspace.domain.classification import RepoKind
    from herdr_kit.workspace.domain.manifest import ParentManifest, RepoProfile


@dataclass(frozen=True, slots=True)
class RepoTarget:
    key: str
    """herdr-flow repo key: what plans and flow keys name the repo by."""
    profile: RepoProfile
    worker: str
    gates: tuple[tuple[str, str], ...]
    """``(role, agent)`` pairs in configuration order."""
    commit_key_prefix: str | None

    @property
    def kinds(self) -> tuple[RepoKind, ...]:
        return self.profile.kinds

    @property
    def registrable(self) -> bool:
        """Whether herdr-flow may drive it (a backend or frontend, never QA)."""
        return side_of(self.kinds) is not None

    @property
    def suffix_budget(self) -> int:
        """The longest agent suffix whose flow agent names still fit herdr's limit."""
        return branch_budget(self.worker, dict(self.gates))


def targets_from(
    manifest: ParentManifest, config: FlowConfig | None, parent_dir: str
) -> dict[str, RepoTarget]:
    """``key -> target`` for every repo of the manifest, registrable or not.

    A repo is looked up in ``config`` by its slug key, then by its checkout path; a repo
    configured under another key keeps that key (it is what herdr-flow knows it by).

    Raises:
        ConfigError: the repo's config entry is invalid (no worker, bad gates).
    """
    targets: dict[str, RepoTarget] = {}
    for profile in manifest.repos:
        key = slugify(profile.name)
        path = str(PurePosixPath(parent_dir) / profile.path)
        configured = _configured_key(config, key, path) if config is not None else None
        target = (
            _configured(configured, profile, config)
            if config is not None and configured is not None
            else _defaulted(key, profile)
        )
        targets[target.key] = target
    return targets


def _configured_key(config: FlowConfig, key: str, path: str) -> str | None:
    if isinstance(config.repos.get(key), dict):
        return key
    for name, entry in config.repos.items():
        if isinstance(entry, dict) and PurePosixPath(
            str(cast("dict[str, object]", entry).get("path", ""))
        ) == PurePosixPath(path):
            return name
    return None


def _configured(name: str, profile: RepoProfile, config: FlowConfig) -> RepoTarget:
    prefix = config.repo_entry(name).get("commit_key_prefix")
    return RepoTarget(
        key=name,
        profile=profile,
        worker=config.repo_settings(name).worker,
        gates=tuple(config.repo_gates(name).items()),
        commit_key_prefix=prefix.strip().upper() if isinstance(prefix, str) and prefix else None,
    )


def _defaulted(key: str, profile: RepoProfile) -> RepoTarget:
    defaults = repo_defaults(key)
    gates = cast("dict[str, str]", defaults["gates"])
    return RepoTarget(key, profile, cast("str", defaults["worker"]), tuple(gates.items()), None)
