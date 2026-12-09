"""The bundled harness, loaded once for tests that build prompts."""

from __future__ import annotations

from functools import cache
from typing import TYPE_CHECKING

from herdr_kit.adapters.fs_harness import load_builtin_harness

if TYPE_CHECKING:
    from herdr_kit.harness.domain.harness import Harness


@cache
def builtin_harness() -> Harness:
    return load_builtin_harness()
