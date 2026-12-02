"""Where the static test guard's tests find ``node`` and a ``typescript`` package.

``HERDR_KIT_TYPESCRIPT_FROM`` must name a folder ``typescript`` resolves from (for
example a front repo with its dependencies installed). Without it, or without
``node``, the tests skip with the reason.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ENV = "HERDR_KIT_TYPESCRIPT_FROM"
RESOLVE = "require.resolve('typescript', { paths: [process.argv[1]] })"


def typescript_from() -> str | None:
    node = shutil.which("node")
    configured = os.environ.get(ENV)
    if node is None or not configured:
        return None
    folder = Path(configured)
    probe = subprocess.run(
        [node, "-e", RESOLVE, str(folder)], capture_output=True, check=False, timeout=30
    )
    return str(folder) if probe.returncode == 0 else None


TYPESCRIPT_FROM = typescript_from()
needs_typescript = pytest.mark.skipif(
    TYPESCRIPT_FROM is None,
    reason=f"node or a typescript package is missing: set {ENV} to a folder that has it",
)
