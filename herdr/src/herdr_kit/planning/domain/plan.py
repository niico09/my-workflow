"""A plan: the owner's task broken into a DAG of tasks, one herdr-flow flow each.

The plan is the unit herdr-orq persists (``plan.json``) and later dispatches. Its
invariants (ids, dependencies, repos, branches, ordering of overlapping work) are not
checked here but by :func:`herdr_kit.planning.domain.validation.validate_plan`, so a
plan read back from a model's answer can be reported violation by violation.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Mapping

SCHEMA_VERSION = 1
MAX_TASKS = 12
"""A larger plan is a runaway plan: split the owner's task instead."""
SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
"""Task ids and branch names: lowercase words joined by single dashes."""

type Document = dict[str, object]


class PlanFormatError(Exception):
    """A plan document has another schema version or an invalid shape."""


@dataclass(frozen=True, slots=True)
class PlannedTask:
    """One unit of work for one repo, delivered as one branch and one PR."""

    id: str
    repo: str
    """The herdr-flow repo key (slug of the repo folder, e.g. ``acme-be``)."""
    branch: str
    title: str
    body: str
    """The Markdown task the developer agent receives, in the owner's language."""
    depends_on: tuple[str, ...] = ()
    touches: tuple[str, ...] = ()
    """Repo-relative paths or modules the task changes; ``.`` is the whole repo."""
    acceptance: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Plan:
    scope: str
    """What the run delivers, in a few sentences."""
    tasks: tuple[PlannedTask, ...]
    api_contract: str | None = None
    """Markdown contract every task of the run shares (endpoints, payloads), when the
    work spans repos that must agree on an interface."""

    def task(self, task_id: str) -> PlannedTask | None:
        return next((t for t in self.tasks if t.id == task_id), None)

    def to_document(self) -> Document:
        return {
            "schema_version": SCHEMA_VERSION,
            "scope": self.scope,
            "api_contract": self.api_contract,
            "tasks": [_task_document(t) for t in self.tasks],
        }

    @classmethod
    def from_document(cls, document: object) -> Plan:
        """Raises :class:`PlanFormatError` unless ``document`` is a current plan."""
        try:
            root = _object(document)
            if root.get("schema_version") != SCHEMA_VERSION:
                raise PlanFormatError(f"unsupported schema_version {root.get('schema_version')!r}")
            contract = root.get("api_contract")
            return cls(
                scope=_str(root["scope"]),
                tasks=tuple(_task(_object(t)) for t in _list(root["tasks"])),
                api_contract=None if contract is None else _str(contract),
            )
        except (KeyError, TypeError) as exc:
            raise PlanFormatError(f"invalid plan: {exc}") from exc


def _task_document(task: PlannedTask) -> Document:
    return {
        "id": task.id,
        "repo": task.repo,
        "branch": task.branch,
        "title": task.title,
        "body": task.body,
        "depends_on": list(task.depends_on),
        "touches": list(task.touches),
        "acceptance": list(task.acceptance),
    }


def _task(entry: Mapping[str, object]) -> PlannedTask:
    return PlannedTask(
        id=_str(entry["id"]),
        repo=_str(entry["repo"]),
        branch=_str(entry["branch"]),
        title=_str(entry["title"]),
        body=_str(entry["body"]),
        depends_on=_strings(entry["depends_on"]),
        touches=_strings(entry["touches"]),
        acceptance=_strings(entry["acceptance"]),
    )


def _object(value: object) -> Mapping[str, object]:
    if not isinstance(value, dict):
        raise TypeError("expected an object")
    return cast("Mapping[str, object]", value)


def _list(value: object) -> list[object]:
    if not isinstance(value, list):
        raise TypeError("expected a list")
    return cast("list[object]", value)


def _str(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError(f"expected a string, got {value!r}")
    return value


def _strings(value: object) -> tuple[str, ...]:
    return tuple(_str(item) for item in _list(value))


def task_markdown(task: PlannedTask, api_contract: str | None) -> str:
    """The task file a developer agent receives: its brief, acceptance criteria, the
    paths it is expected to touch, the tasks it builds on and the run's shared API contract."""
    lines = [f"# {task.title}", "", task.body.strip(), ""]
    if task.acceptance:
        lines += ["## Acceptance criteria", "", *(f"- [ ] {a}" for a in task.acceptance), ""]
    if task.touches:
        lines += ["## Touches", "", *(f"- `{t}`" for t in task.touches), ""]
    if task.depends_on:
        lines += ["## Builds on", "", *(f"- {d}" for d in task.depends_on), ""]
    if api_contract:
        lines += ["## API contract", "", api_contract.strip(), ""]
    return "\n".join(lines)
