"""``flow.json`` on disk: load it validated, or read and rewrite it as a raw document."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

from herdr_kit.flow.domain.config import FlowConfig
from herdr_kit.flow.domain.errors import ConfigError

DEFAULT_CONFIG_PATH = "~/.config/herdr/flow.json"


def load_flow_config(path: str) -> FlowConfig:
    """Read, parse and validate the config at ``path`` (``~`` is expanded).

    Raises:
        ConfigError: the file does not exist, is not JSON, or fails validation.
    """
    target = Path(path).expanduser()
    try:
        raw = target.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ConfigError(f"config not found: {target}") from exc
    try:
        document: object = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{target}: invalid JSON: {exc}") from exc
    return FlowConfig.from_document(document, str(target))


def load_optional_flow_config(path: str) -> FlowConfig | None:
    """Like :func:`load_flow_config`, but ``None`` when there is no config file yet.

    Raises:
        ConfigError: the file exists but is not JSON or fails validation.
    """
    if not Path(path).expanduser().exists():
        return None
    return load_flow_config(path)


class FlowConfigDocumentFile:
    """The raw document at ``path``, rewritten atomically with a backup beside it."""

    def __init__(self, path: str) -> None:
        self._path = Path(path).expanduser()

    @property
    def location(self) -> str:
        return str(self._path)

    def read(self) -> object | None:
        try:
            raw = self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ConfigError(f"{self._path}: invalid JSON: {exc}") from exc

    def write(self, document: object, stamp: str) -> str | None:
        backup: Path | None = None
        if self._path.exists():
            backup = self._path.with_name(f"{self._path.name}.bak-{stamp}")
            shutil.copy2(self._path, backup)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_name(f".{self._path.name}.tmp")
        tmp.write_text(json.dumps(document, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, self._path)  # noqa: PTH105 (atomic rename on the same filesystem)
        return str(backup) if backup else None
