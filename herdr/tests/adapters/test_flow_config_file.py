"""Loading flow.json from disk."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from herdr_kit.adapters.flow_config_file import FlowConfigDocumentFile, load_flow_config
from herdr_kit.flow.domain.errors import ConfigError

if TYPE_CHECKING:
    from pathlib import Path


def test_loads_a_valid_document(tmp_path: Path) -> None:
    path = tmp_path / "flow.json"
    path.write_text('{"repos": {"demo": {"worker": "demo-dev"}}}', encoding="utf-8")

    config = load_flow_config(str(path))

    assert config.repo_names() == ["demo"]


def test_missing_file_names_the_expanded_path(tmp_path: Path) -> None:
    path = tmp_path / "missing.json"

    with pytest.raises(ConfigError, match=f"^config not found: {path}$"):
        load_flow_config(str(path))


def test_invalid_json_is_a_config_error(tmp_path: Path) -> None:
    path = tmp_path / "flow.json"
    path.write_text("{nope", encoding="utf-8")

    with pytest.raises(ConfigError, match="invalid JSON"):
        load_flow_config(str(path))


def test_raw_document_is_none_when_missing_and_an_error_when_not_json(tmp_path: Path) -> None:
    path = tmp_path / "flow.json"
    assert FlowConfigDocumentFile(str(path)).read() is None

    path.write_text("{oops", encoding="utf-8")
    with pytest.raises(ConfigError, match="invalid JSON"):
        FlowConfigDocumentFile(str(path)).read()


def test_write_keeps_a_byte_identical_backup_and_replaces_the_file(tmp_path: Path) -> None:
    path = tmp_path / "flow.json"
    original = '{"repos": {"a": {"worker": "a-1"}}}'
    path.write_text(original, encoding="utf-8")
    config = FlowConfigDocumentFile(str(path))

    backup = config.write(
        {"repos": {"a": {"worker": "a-1"}, "b": {"worker": "b-1"}}}, "20261126T120000Z"
    )

    assert backup == str(tmp_path / "flow.json.bak-20261126T120000Z")
    assert (tmp_path / "flow.json.bak-20261126T120000Z").read_text(encoding="utf-8") == original
    assert config.read() == {"repos": {"a": {"worker": "a-1"}, "b": {"worker": "b-1"}}}
    assert not (tmp_path / ".flow.json.tmp").exists()


def test_write_without_a_previous_file_creates_it_without_backup(tmp_path: Path) -> None:
    config = FlowConfigDocumentFile(str(tmp_path / "herdr" / "flow.json"))

    assert config.write({"repos": {}}, "stamp") is None
    assert config.read() == {"repos": {}}
