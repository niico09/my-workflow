"""Shared harness for the herdr-flow characterization suite.

Every test runs once per implementation (``HERDR_FLOW_IMPL`` restricts it to one):

* ``snapshot``: the frozen legacy script (``legacy/herdr_flow.py``, or the path in
  ``HERDR_FLOW_SCRIPT``);
* ``package``: the migrated ``herdr_kit`` entry point (``python -m herdr_kit.cli.flow``,
  the module behind the ``herdr-flow`` console script).

Both run against the same sandbox and the same golden files:

* ``--config`` and ``--state-dir`` point into ``tmp_path``; ``HOME`` and the XDG
  directories do too, so the user's real ``~/.config/herdr`` and
  ``~/.local/state/herdr`` are never read or written;
* a recording fake shadows ``herdr``, ``herdr-layout``, ``herdr-flow``, ``gh``,
  ``systemd-run`` and ``systemctl`` at the front of ``PATH``. It appends its argv to a
  JSON-lines log and answers from canned rules, so no real multiplexer, GitHub
  remote or systemd unit is ever touched;
* ``git`` is the real binary, used only on throwaway repositories inside
  ``tmp_path`` with global and system git config disabled.
"""

from __future__ import annotations

import importlib
import importlib.util
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from support.sandbox import PACKAGE_ENTRY, Sandbox, default_config

__all__ = ["Sandbox", "default_config"]

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import ModuleType

REPO_ROOT = Path(__file__).resolve().parents[2]
# HERDR_FLOW_SCRIPT points the snapshot implementation at another single-file script.
LEGACY_SCRIPT = Path(os.environ.get("HERDR_FLOW_SCRIPT", REPO_ROOT / "legacy" / "herdr_flow.py"))
PACKAGE_MODULE = "herdr_kit.cli._legacy_flow"
# HERDR_FLOW_IMPL=snapshot|package runs the suite against one implementation only.
IMPL_ENV = "HERDR_FLOW_IMPL"
GOLDEN_DIR = Path(__file__).parent / "golden"
UPDATE_GOLDEN_ENV = "UPDATE_GOLDEN"


def load_legacy_module() -> ModuleType:
    """Import the legacy script as a module without executing ``main``."""
    spec = importlib.util.spec_from_file_location("herdr_flow_legacy", LEGACY_SCRIPT)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {LEGACY_SCRIPT}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@dataclass(frozen=True)
class Implementation:
    """One herdr-flow implementation under characterization."""

    name: str
    command: tuple[str, ...]
    load: Callable[[], ModuleType]


IMPLEMENTATIONS = {
    "snapshot": Implementation(
        "snapshot", (sys.executable, str(LEGACY_SCRIPT)), load_legacy_module
    ),
    "package": Implementation(
        "package",
        (sys.executable, "-m", PACKAGE_ENTRY),
        lambda: importlib.import_module(PACKAGE_MODULE),
    ),
}


def _selected_implementations() -> list[str]:
    wanted = os.environ.get(IMPL_ENV)
    if not wanted:
        return list(IMPLEMENTATIONS)
    if wanted not in IMPLEMENTATIONS:
        raise pytest.UsageError(f"{IMPL_ENV} must be one of {sorted(IMPLEMENTATIONS)}")
    return [wanted]


@pytest.fixture(scope="session", params=_selected_implementations())
def implementation(request: pytest.FixtureRequest) -> Implementation:
    return IMPLEMENTATIONS[request.param]


@pytest.fixture(scope="session")
def legacy(implementation: Implementation) -> ModuleType:
    return implementation.load()


@pytest.fixture
def sandbox(tmp_path: Path, implementation: Implementation) -> Sandbox:
    return Sandbox(tmp_path, implementation.command)


@pytest.fixture
def inprocess(sandbox: Sandbox, monkeypatch: pytest.MonkeyPatch) -> Sandbox:
    """Same sandbox, applied to this process for tests that call legacy functions directly."""
    for name in list(os.environ):
        if name.startswith(("HERDR_", "GIT_")):
            monkeypatch.delenv(name)
    for name, value in sandbox.env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.chdir(sandbox.root)
    return sandbox


def _assert_golden(name: str, actual: str) -> None:
    """Compare against ``golden/<name>``; set UPDATE_GOLDEN=1 to (re)write it."""
    path = GOLDEN_DIR / name
    if os.environ.get(UPDATE_GOLDEN_ENV) == "1":
        path.write_text(actual, encoding="utf-8")
        return
    if not path.exists():
        pytest.fail(f"missing golden file {path}; run with {UPDATE_GOLDEN_ENV}=1 and review it")
    assert actual == path.read_text(encoding="utf-8")


@pytest.fixture
def golden() -> Any:
    return _assert_golden
