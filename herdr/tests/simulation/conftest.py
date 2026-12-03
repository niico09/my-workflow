"""Fixtures of the edge-case simulation pack."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from simulation.world import World

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    return World(tmp_path, monkeypatch)
