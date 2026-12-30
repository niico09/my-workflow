"""The paths a task declares, against the paths its diff really changes."""

from __future__ import annotations

import pytest
from support.planning_fixtures import task

from herdr_kit.flow.domain.scope_check import (
    MAX_LISTED_PATHS,
    out_of_scope,
    parse_touches,
    scope_warning,
)
from herdr_kit.planning.domain.plan import task_markdown


def test_the_touches_section_is_parsed_with_or_without_backticks() -> None:
    text = "# T\n\n- not a touch\n\n## Touches\n\n- `src/api`\n- src/b.py\n\n## Other\n\n- no\n"

    assert parse_touches(text) == ("src/api", "src/b.py")


@pytest.mark.parametrize("text", [None, "", "# T\n\nbody\n", "## Touches\n\nprose only\n"])
def test_a_task_that_declares_nothing_is_exempt(text: str | None) -> None:
    assert parse_touches(text) == ()


def test_the_planner_task_file_round_trips_its_touches() -> None:
    planned = task("a", touches=("src/api", "src/__init__.py"))

    assert parse_touches(task_markdown(planned, "POST /x")) == ("src/api", "src/__init__.py")


@pytest.mark.parametrize(
    ("touch", "path", "inside"),
    [
        ("src/api", "src/api/users.py", True),
        ("./src/api/", "src/api/users.py", True),
        ("src/a.py", "src/a.py", True),
        (".", "anything/at/all.py", True),
        ("src/**/*.py", "src/deep/er/x.py", True),
        ("src/app/[id]", "src/app/[id]/page.tsx", True),
        ("src/app/[id]/**", "src/app/[id]/page.tsx", True),
        ("src/app/[...slug]/*.tsx", "src/app/[...slug]/page.tsx", True),
        ("/src/api", "src/api/users.py", True),
        ("packages/*/src", "packages/web/src/index.ts", True),
        ("src/app/[id]/**", "src/app/i/page.tsx", False),
        ("packages/*/src", "packages/web/lib/index.ts", False),
        ("src/api", "src/api_v2/users.py", False),
        ("src/a.py", "src/b.py", False),
        ("src/*.py", "src/deep/x.py", False),
    ],
)
def test_a_path_is_in_scope_when_a_touch_covers_it(touch: str, path: str, inside: bool) -> None:
    assert out_of_scope([path], (touch,)) == (() if inside else (path,))


def test_tests_and_docs_are_never_out_of_scope_but_config_is() -> None:
    changed = ["tests/test_a.py", "README.md", "requirements.txt", "Dockerfile", "src/a.py"]

    assert out_of_scope(changed, ("src/a.py",)) == ("Dockerfile", "requirements.txt")


def test_no_declared_touches_means_nothing_is_out_of_scope() -> None:
    assert out_of_scope(["src/a.py"], ()) == ()


def test_the_warning_lists_the_paths_and_caps_them() -> None:
    assert scope_warning(()) is None
    few = scope_warning(("src/b.py",))
    assert few is not None
    assert "src/b.py" in few
    assert "Revertí" not in few  # an approved diff must not be reopened by this notice

    many = scope_warning(tuple(f"src/{n:03}.py" for n in range(MAX_LISTED_PATHS + 3)))
    assert many is not None
    assert f"src/{MAX_LISTED_PATHS - 1:03}.py" in many
    assert f"src/{MAX_LISTED_PATHS:03}.py" not in many
    assert "3 más" in many
