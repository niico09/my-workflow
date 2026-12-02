"""The Markdown task file a developer agent receives for one planned task."""

from __future__ import annotations

from support.planning_fixtures import task

from herdr_kit.planning.domain.plan import task_markdown


def test_the_task_file_has_title_body_acceptance_and_dependencies() -> None:
    text = task_markdown(task("screen", depends_on=("api",)), None)

    assert text.startswith("# Do screen\n")
    assert "Implement screen." in text
    assert "- [ ] screen works" in text
    assert "api" in text
    assert "API contract" not in text


def test_the_shared_contract_is_inlined() -> None:
    assert "## API contract\n\nPOST /x" in task_markdown(task("a"), "POST /x")
