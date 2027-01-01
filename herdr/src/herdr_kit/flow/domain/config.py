"""Typed view over a ``flow.json`` document.

Frozen dataclasses rather than pydantic models, on purpose: the legacy tool validates
the top-level shape and agent names at load time but each repo entry only when a command
touches it (``status`` reports a broken entry per row instead of failing), and its error
messages are characterized byte for byte. A hand-written lazy view keeps both; an eager
pydantic model would change when and how errors surface. It also keeps the domain free
of third-party imports.

Loading the document from disk is an adapter concern
(:mod:`herdr_kit.adapters.flow_config_file`).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

from herdr_kit.flow.domain.copy_files import copy_files
from herdr_kit.flow.domain.errors import ConfigError, UnknownRepoError

if TYPE_CHECKING:
    from collections.abc import Mapping

    from herdr_kit.flow.domain.copy_files import EnvCopy

DEFAULT_MAX_ROUNDS = 2
DEFAULT_MAX_PARALLEL = 3
"""How many flows herdr-orq runs at once unless ``defaults.max_parallel`` says otherwise."""
DEFAULT_TIMEOUT_MS = 900_000
MIN_TIMEOUT_MS = 1000
ROLE_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
# herdr agent names share the gate-role shape and must be unique among live agents.
AGENT_RE = ROLE_RE

type JsonObject = Mapping[str, object]


def _as_object(value: object) -> JsonObject | None:
    return cast("JsonObject", value) if isinstance(value, dict) else None


def _is_positive_int(value: object, minimum: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= minimum


@dataclass(frozen=True, slots=True)
class LangSmithConfig:
    """Optional ``defaults.langsmith`` settings in ``flow.json`` (never holds an API key)."""

    enabled: bool = False
    project: str | None = None
    endpoint: str | None = None
    workspace_id: str | None = None


@dataclass(frozen=True, slots=True)
class RepoSettings:
    """The validated per-repo settings every flow over that repo shares."""

    name: str
    worker: str
    max_rounds: int
    timeout_ms: int


@dataclass(frozen=True, slots=True)
class FlowConfig:
    """A ``flow.json`` document whose top-level shape is known to be valid.

    Build it with :meth:`from_document` to validate; entries are validated on access.
    """

    document: JsonObject

    @classmethod
    def from_document(cls, document: object, source: str) -> FlowConfig:
        """Validate the top-level shape and every agent name; ``source`` names the file.

        Raises:
            ConfigError: not an object, no non-empty ``repos`` object, or an agent name
                that is invalid or shared by two repos.
        """
        root = _as_object(document)
        if root is None:
            raise ConfigError(f"{source}: expected a JSON object")
        repos = _as_object(root.get("repos"))
        if not repos:
            raise ConfigError(f"{source}: expected a non-empty 'repos' object")
        config = cls(root)
        config.validate_agent_names()
        return config

    @property
    def repos(self) -> JsonObject:
        """The raw ``repos`` object (guaranteed to be an object by construction)."""
        return cast("JsonObject", self.document["repos"])

    @property
    def defaults(self) -> JsonObject:
        """The raw ``defaults`` object, empty when absent."""
        return _as_object(self.document.get("defaults")) or {}

    @property
    def max_parallel(self) -> int:
        """``defaults.max_parallel`` (default :data:`DEFAULT_MAX_PARALLEL`).

        Raises:
            ConfigError: it is not an integer >= 1.
        """
        value = self.defaults.get("max_parallel", DEFAULT_MAX_PARALLEL)
        if not _is_positive_int(value, 1):
            raise ConfigError("defaults: 'max_parallel' must be an integer >= 1")
        return cast("int", value)

    @property
    def langsmith(self) -> LangSmithConfig:
        """Optional ``defaults.langsmith`` block (disabled when absent).

        Raises:
            ConfigError: malformed fields or an ``api_key`` stored in ``flow.json``.
        """
        raw = self.defaults.get("langsmith")
        if raw is None:
            return LangSmithConfig()
        entry = _as_object(raw)
        if entry is None:
            raise ConfigError("defaults.langsmith: expected a JSON object")
        if "api_key" in entry:
            raise ConfigError(
                "defaults.langsmith: do not store 'api_key' in flow.json; set LANGSMITH_API_KEY"
            )
        enabled = entry.get("enabled", False)
        if not isinstance(enabled, bool):
            raise ConfigError("defaults.langsmith: 'enabled' must be a boolean")
        project = entry.get("project")
        if project is not None and (not isinstance(project, str) or not project.strip()):
            raise ConfigError("defaults.langsmith: 'project' must be a non-empty string")
        endpoint = entry.get("endpoint")
        if endpoint is not None and (not isinstance(endpoint, str) or not endpoint.strip()):
            raise ConfigError("defaults.langsmith: 'endpoint' must be a non-empty string")
        workspace_id = entry.get("workspace_id")
        if workspace_id is not None and (
            not isinstance(workspace_id, str) or not workspace_id.strip()
        ):
            raise ConfigError("defaults.langsmith: 'workspace_id' must be a non-empty string")
        return LangSmithConfig(
            enabled=enabled,
            project=project.strip() if isinstance(project, str) else None,
            endpoint=endpoint.strip() if isinstance(endpoint, str) else None,
            workspace_id=workspace_id.strip() if isinstance(workspace_id, str) else None,
        )

    @property
    def parents(self) -> JsonObject:
        """The raw ``parents`` object, empty when absent."""
        return _as_object(self.document.get("parents")) or {}

    def parent_key_at(self, path: str) -> str | None:
        """The ``parents`` key whose ``path`` is ``path`` (trailing slashes ignored)."""
        wanted = path.rstrip("/") or "/"
        for key, entry in sorted(self.parents.items()):
            value = (_as_object(entry) or {}).get("path")
            if isinstance(value, str) and (value.rstrip("/") or "/") == wanted:
                return key
        return None

    def verification_copy_files(self, parent: str) -> tuple[EnvCopy, ...]:
        """The validated ``parents.<parent>.verification.copy_files`` allowlist; empty
        for an unknown parent or one without the key.

        Raises:
            ConfigError: an entry is malformed or unsafe (see
                :mod:`herdr_kit.flow.domain.copy_files`).
        """
        entry = _as_object(self.parents.get(parent))
        return copy_files(parent, entry, self.repos) if entry is not None else ()

    def repo_base_branch(self, name: str) -> str | None:
        """The configured PR base branch of repo ``name`` (``base_branch``), if any."""
        entry = _as_object(self.repos.get(name)) or {}
        value = entry.get("base_branch")
        return value.strip() if isinstance(value, str) and value.strip() else None

    def repo_names(self) -> list[str]:
        """Configured repo names, sorted."""
        return sorted(self.repos)

    def validate_agent_names(self) -> None:
        """Fail when two bases would share an agent name or a name is not usable.

        A flow key only appends a suffix, so two repos already sharing a base name can
        never be separated later: their parallel flows would drive the same agent.

        Raises:
            ConfigError: the first invalid or shared agent name, in repo-name order.
        """
        owner: dict[str, str] = {}
        for repo_name in self.repo_names():
            entry = _as_object(self.repos[repo_name])
            if entry is None:
                continue
            for label, agent in _agent_names(entry):
                if not AGENT_RE.match(agent):
                    raise ConfigError(
                        f"repo {repo_name!r}: {label} agent {agent!r} is not a valid herdr "
                        f"agent name ({AGENT_RE.pattern})"
                    )
                if agent in owner:
                    raise ConfigError(
                        f"agent name {agent!r} is used by both {owner[agent]!r} and "
                        f"{repo_name!r} ({label}); parallel flows would share one agent"
                    )
                owner[agent] = repo_name

    def repo_settings(self, name: str) -> RepoSettings:
        """Validated settings of repo ``name``, falling back to ``defaults``.

        Raises:
            UnknownRepoError: ``name`` is not configured.
            ConfigError: the entry has no worker or an out-of-range round cap/timeout.
        """
        entry = self.repo_entry(name)
        worker = entry.get("worker")
        if not isinstance(worker, str) or not worker.strip():
            raise ConfigError(f"repo {name!r}: 'worker' must be a non-empty agent name")
        defaults = self.defaults
        max_rounds = entry.get("max_rounds", defaults.get("max_rounds", DEFAULT_MAX_ROUNDS))
        timeout_ms = entry.get("timeout_ms", defaults.get("timeout_ms", DEFAULT_TIMEOUT_MS))
        if not _is_positive_int(max_rounds, 1):
            raise ConfigError(f"repo {name!r}: 'max_rounds' must be an integer >= 1")
        if not _is_positive_int(timeout_ms, MIN_TIMEOUT_MS):
            raise ConfigError(f"repo {name!r}: 'timeout_ms' must be an integer >= 1000")
        return RepoSettings(name, worker.strip(), cast("int", max_rounds), cast("int", timeout_ms))

    def repo_entry(self, name: str) -> JsonObject:
        """The raw entry of repo ``name``.

        Raises:
            UnknownRepoError: ``name`` is not configured (or its entry is not an object).
        """
        entry = _as_object(self.repos.get(name))
        if entry is None:
            raise UnknownRepoError(
                f"unknown repo {name!r} (config has: {', '.join(self.repo_names())})"
            )
        return entry

    def repo_gates(self, name: str) -> dict[str, str]:
        """``role -> agent name`` of repo ``name``; empty when it runs without gates.

        Raises:
            ConfigError: ``gates`` is not an object, a role is invalid or an agent empty.
        """
        raw = self.repos[name]
        entry = _as_object(raw) or {}
        gates_value = entry.get("gates")
        empty: JsonObject = {}
        gates = _as_object(gates_value) if gates_value else empty
        if gates is None:
            raise ConfigError(f"repo {name!r}: 'gates' must be an object of role->agent name")
        result: dict[str, str] = {}
        for role, agent in gates.items():
            if not ROLE_RE.match(role):
                raise ConfigError(
                    f"repo {name!r}: gate role must match {ROLE_RE.pattern}, got {role!r}"
                )
            if not isinstance(agent, str) or not agent.strip():
                raise ConfigError(f"repo {name!r}: gate {role!r} needs a non-empty agent name")
            result[role] = agent.strip()
        return result


def _agent_names(entry: JsonObject) -> list[tuple[str, str]]:
    """``(label, agent)`` for the worker and each gate that names a non-blank agent."""
    pairs: list[tuple[str, str]] = []
    worker = entry.get("worker")
    if isinstance(worker, str) and worker.strip():
        pairs.append(("worker", worker.strip()))
    gates_value = entry.get("gates")
    gates = _as_object(gates_value) if gates_value else None
    if gates is not None:
        for role, agent in gates.items():
            if isinstance(agent, str) and agent.strip():
                pairs.append((f"gate {role!r}", agent.strip()))
    return pairs
