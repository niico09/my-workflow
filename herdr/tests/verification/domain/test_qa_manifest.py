"""QA manifest handling: point it at the integration worktrees, find its ports."""

from __future__ import annotations

import copy

import pytest

from herdr_kit.verification.domain.stack import (
    StackConfigError,
    compose_dirs,
    declared_ports,
    manifest_sides,
    report_dir,
    rewrite_manifest,
)

MANIFEST: dict[str, object] = {
    "project": "acme",
    "repos": {
        "be": {"github": "Acme/be", "local": "/home/u/Acme/Acme-be"},
        "fe": {"github": "Acme/fe", "local": "/home/u/Acme/Acme-fe"},
    },
    "services": [
        {
            "id": "postgres",
            "kind": "docker-compose",
            "cwd": "{repo.be.local}",
            "health": {"check": "docker compose exec -T postgres pg_isready"},
        },
        {
            "id": "emulators",
            "kind": "process",
            "cwd": "{repo.be.local}",
            "port_free_check": 4000,
            "health": {"url": "http://localhost:4000"},
            "ports_detail": {"auth": 9099, "firestore": 8080, "ui": 4000},
        },
        {"id": "db", "kind": "docker-run", "port": "5433", "health": {"port": 5433}},
    ],
    "fe": {"boot_strategy": "e2e-driven", "process": {"health": {"url": "http://127.0.0.1:8081/"}}},
    "users": [{"role": "Cliente", "email": "a@b.test", "password": "x"}],
    "report_dir": "reports/acme",
}
LOCALS = {"be": "/run/integ/acme-be", "fe": "/run/integ/acme-fe"}


def test_only_the_repo_locals_change() -> None:
    original = copy.deepcopy(MANIFEST)

    rewritten = rewrite_manifest(MANIFEST, LOCALS)

    assert rewritten["repos"] == {
        "be": {"github": "Acme/be", "local": "/run/integ/acme-be"},
        "fe": {"github": "Acme/fe", "local": "/run/integ/acme-fe"},
    }
    assert {k: v for k, v in rewritten.items() if k != "repos"} == {
        k: v for k, v in MANIFEST.items() if k != "repos"
    }
    assert original == MANIFEST


def test_a_side_the_manifest_does_not_declare_is_refused() -> None:
    with pytest.raises(StackConfigError, match=r"repos\.fe"):
        rewrite_manifest({"repos": {"be": {"local": "/x"}}}, LOCALS)


def test_every_declared_port_is_found_once_and_sorted() -> None:
    assert declared_ports(MANIFEST) == (4000, 5433, 8080, 8081, 9099)


def test_compose_dirs_expand_the_repo_placeholders() -> None:
    assert compose_dirs(MANIFEST, LOCALS) == ("/run/integ/acme-be",)


def test_sides_and_report_dir() -> None:
    assert manifest_sides(MANIFEST) == ("be", "fe")
    assert report_dir(MANIFEST) == "reports/acme"
    assert report_dir({}) == ""  # client-up then logs under <harness>/logs
