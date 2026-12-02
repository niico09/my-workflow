"""RegisterWorkspace: merge into flow.json, validate, back up, never overwrite."""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest
from support.workspace_fakes import FixedClock

from herdr_kit.flow.domain.errors import ConfigError
from herdr_kit.workspace.application.register import RegisterWorkspace, registration_for
from herdr_kit.workspace.domain.classification import RepoKind


@dataclass
class FakeConfig:
    document: object | None = None
    writes: list[tuple[object, str]] = field(default_factory=list)

    @property
    def location(self) -> str:
        return "/cfg/flow.json"

    def read(self) -> object | None:
        return self.document

    def write(self, document: object, stamp: str) -> str | None:
        self.writes.append((document, stamp))
        return None if self.document is None else f"/cfg/flow.json.bak-{stamp}"


REGISTRATION = registration_for(
    "/work/Acme",
    [("Acme-be", (RepoKind.BACKEND,)), ("Acme-fe", (RepoKind.FRONTEND, RepoKind.E2E))],
)


def test_keys_are_slugs_of_the_directory_names() -> None:
    assert REGISTRATION.parent_key == "acme"
    assert [(r.key, r.path, r.side) for r in REGISTRATION.repos] == [
        ("acme-be", "/work/Acme/Acme-be", "back"),
        ("acme-fe", "/work/Acme/Acme-fe", "front"),
    ]


def test_only_development_repos_are_registered_the_rest_are_reported() -> None:
    registration = registration_for(
        "/work/Acme",
        [
            ("Acme-be", (RepoKind.BACKEND,)),
            ("qa-lab", (RepoKind.QA,)),
            ("Acme-e2e", (RepoKind.E2E,)),
            ("tools", (RepoKind.LIBRARY,)),
            ("ops", (RepoKind.INFRA,)),
            ("notes", (RepoKind.UNKNOWN,)),
        ],
    )

    assert [r.key for r in registration.repos] == ["acme-be"]
    assert registration.skipped == (
        "qa-lab: qa is not a development repo",
        "acme-e2e: e2e is not a development repo",
        "tools: library is not a development repo",
        "ops: infra is not a development repo",
        "notes: unknown is not a development repo",
    )


def test_writes_the_merged_config_with_a_timestamped_backup() -> None:
    config = FakeConfig({"repos": {"other": {"worker": "other-1", "path": "/x"}}})

    report = RegisterWorkspace(config, FixedClock()).run(REGISTRATION)

    assert report.written
    assert report.backup == "/cfg/flow.json.bak-20261126T120000Z"
    written, stamp = config.writes[0]
    assert stamp == "20261126T120000Z"
    assert isinstance(written, dict)
    assert written["repos"]["other"] == {"worker": "other-1", "path": "/x"}
    assert "+ repos.acme-be" in report.changes


def test_dry_run_reports_the_changes_and_writes_nothing() -> None:
    config = FakeConfig()

    report = RegisterWorkspace(config, FixedClock()).run(REGISTRATION, dry_run=True)

    assert not report.written
    assert report.changes
    assert config.writes == []


def test_nothing_to_add_writes_nothing() -> None:
    config = FakeConfig()
    RegisterWorkspace(config, FixedClock()).run(REGISTRATION)
    config.document = config.writes[0][0]

    report = RegisterWorkspace(config, FixedClock()).run(REGISTRATION)

    assert report.changes == ()
    assert not report.written
    assert len(config.writes) == 1


def test_a_merge_that_would_leave_an_invalid_config_is_not_written() -> None:
    config = FakeConfig({"repos": {"broken": {"worker": "Not A Valid Name"}}})

    with pytest.raises(ConfigError, match="not a valid herdr agent name"):
        RegisterWorkspace(config, FixedClock()).run(REGISTRATION)
    assert config.writes == []
