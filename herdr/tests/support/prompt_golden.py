"""Byte-for-byte goldens of the prompts herdr-kit sends to models.

They pin what the bundled harness renders, so moving prompt text out of code (or
editing the bundled harness) cannot change a prompt silently. Set UPDATE_GOLDEN=1
to (re)write them, then review the diff.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

GOLDEN_DIR = Path(__file__).resolve().parent.parent / "golden" / "prompts"


def assert_prompt_golden(name: str, actual: str) -> None:
    path = GOLDEN_DIR / name
    if os.environ.get("UPDATE_GOLDEN") == "1":
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(actual, encoding="utf-8")
        return
    if not path.exists():
        pytest.fail(f"missing golden file {path}; run with UPDATE_GOLDEN=1 and review it")
    assert actual == path.read_text(encoding="utf-8")
