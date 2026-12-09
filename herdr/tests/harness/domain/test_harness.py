"""A harness is versioned text: templates with a declared contract and a content id."""

from __future__ import annotations

import pytest

from herdr_kit.harness.domain.harness import (
    Harness,
    HarnessError,
    HarnessId,
    Template,
    build_harness,
    content_digest,
)


def test_template_renders_declared_placeholders_and_leaves_json_braces_alone() -> None:
    template = Template("plan", 'Task: $task\nAnswer {"tasks": []}', frozenset({"task"}))

    assert template.render(task="login") == 'Task: login\nAnswer {"tasks": []}'


def test_template_refuses_a_missing_value() -> None:
    template = Template("plan", "Task: $task in $repo", frozenset({"task", "repo"}))

    with pytest.raises(HarnessError, match=r"plan: missing value for: repo"):
        template.render(task="login")


def test_template_refuses_a_value_it_does_not_declare() -> None:
    template = Template("plan", "Task: $task", frozenset({"task"}))

    with pytest.raises(HarnessError, match=r"plan: unexpected value for: extra"):
        template.render(task="login", extra="x")


def test_template_refuses_text_whose_placeholders_differ_from_the_declaration() -> None:
    with pytest.raises(HarnessError, match=r"plan: undeclared placeholder: repo"):
        Template("plan", "Task: $task in $repo", frozenset({"task"}))
    with pytest.raises(HarnessError, match=r"plan: declared but unused: repo"):
        Template("plan", "Task: $task", frozenset({"task", "repo"}))


def test_dollar_dollar_is_a_literal_dollar() -> None:
    template = Template("cmd", "echo $$HOME for $who", frozenset({"who"}))

    assert template.render(who="me") == "echo $HOME for me"


def test_harness_id_names_version_and_content() -> None:
    harness_id = HarnessId("herdr", "1", "0123456789ab")

    assert str(harness_id) == "herdr@1+0123456789ab"


def test_content_digest_changes_with_any_byte_and_ignores_order() -> None:
    first = content_digest({"a.md": b"one", "b.md": b"two"})

    assert first == content_digest({"b.md": b"two", "a.md": b"one"})
    assert first != content_digest({"a.md": b"one", "b.md": b"tw0"})
    assert first != content_digest({"a.md": b"onetwo", "b.md": b""})
    assert len(first) == 12


MANIFEST = {
    "name": "herdr",
    "version": "1",
    "templates": {"plan": {"file": "plan.md", "placeholders": ["task"]}},
}


def test_build_harness_reads_the_manifest_and_drops_one_trailing_newline() -> None:
    harness = build_harness(MANIFEST, {"plan.md": "Task: $task\n"}, "abcdefabcdef")

    assert str(harness.id) == "herdr@1+abcdefabcdef"
    assert harness.render("plan", task="x") == "Task: x"


def test_build_harness_keeps_inner_and_extra_trailing_newlines() -> None:
    harness = build_harness(MANIFEST, {"plan.md": "Task: $task\n\n"}, "abcdefabcdef")

    assert harness.render("plan", task="x") == "Task: x\n"


def test_build_harness_refuses_a_manifest_missing_a_file() -> None:
    with pytest.raises(HarnessError, match=r"template plan: file not found: plan.md"):
        build_harness(MANIFEST, {}, "abcdefabcdef")


@pytest.mark.parametrize(
    ("manifest", "message"),
    [
        ({"version": "1", "templates": {}}, "name"),
        ({"name": "herdr", "templates": {}}, "version"),
        ({"name": "herdr", "version": "1"}, "templates"),
        ({"name": "Bad Name", "version": "1", "templates": {}}, "name"),
        (
            {"name": "herdr", "version": "1", "templates": {"plan": {"file": "p.md"}}},
            "placeholders",
        ),
    ],
)
def test_build_harness_refuses_an_invalid_manifest(
    manifest: dict[str, object], message: str
) -> None:
    with pytest.raises(HarnessError, match=message):
        build_harness(manifest, {"p.md": ""}, "abcdefabcdef")


def test_unknown_template_is_a_specific_error() -> None:
    harness = Harness(HarnessId("herdr", "1", "abcdefabcdef"), {})

    with pytest.raises(HarnessError, match=r"herdr@1\+abcdefabcdef has no template: plan"):
        harness.render("plan")


def test_require_lists_every_missing_template() -> None:
    harness = build_harness(MANIFEST, {"plan.md": "$task"}, "abcdefabcdef")

    harness.require(["plan"])
    with pytest.raises(HarnessError, match=r"missing templates: brief, gate"):
        harness.require(["plan", "gate", "brief"])


def test_a_placeholder_may_be_called_key() -> None:
    template = Template("contract", "gate $key", frozenset({"key"}))
    harness = Harness(HarnessId("herdr", "1", "abcdefabcdef"), {"contract": template})

    assert template.render(key="demo") == "gate demo"
    assert harness.render("contract", key="demo") == "gate demo"
