"""Node adapters: dependency installs and the front's agentic E2E runner.

The package manager follows the lockfile: ``package-lock.json`` means npm,
``pnpm-lock.yaml`` means pnpm (npm wins when a folder has both).

* :class:`NodeDependencies` installs the locked dependencies (``npm ci`` or ``pnpm
  install --frozen-lockfile``) in every folder of a worktree (root and up to two levels
  down, never inside ``node_modules`` or dot folders) that has a lockfile: a fresh
  integration worktree has no ``node_modules``. ``HUSKY=0`` keeps husky's ``prepare``
  from rewriting the shared repo's hooks path.
* :class:`NodeE2eExecutor` runs the front's ``package.json`` script that invokes the
  agentic runner (``e2e run``; ``test:e2e`` first when it does, else the first such
  script by name) on one test file, artifacts (report, traces, screenshots, videos) in
  ``<dir>``: ``npm run <script> -- <file> --output <dir> --video=on --trace=on``.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, TextIO, cast

from herdr_kit.adapters.process import captured_text, run_process
from herdr_kit.verification.application.ports import DependencyError, E2eRunError

if TYPE_CHECKING:
    from collections.abc import Iterator

    from herdr_kit.adapters.process import CommandRunner, ProcessResult

INSTALL_TIMEOUT_S = 900.0
PREFERRED_E2E_SCRIPT = "test:e2e"
AGENTIC_RUNNER = ("e2e", "run")
"""The first words of a script that runs the agentic E2E runner."""
_MAX_DEPTH = 2


@dataclass(frozen=True, slots=True)
class PackageManager:
    """How one Node package manager installs a lockfile and runs a script."""

    lockfile: str
    install: tuple[str, ...]
    run: tuple[str, ...]
    """``<tool> run``; the script name and its arguments follow."""
    args_separator: tuple[str, ...]
    """What separates the script name from its arguments (npm needs ``--``)."""


NPM = PackageManager(
    "package-lock.json", ("npm", "ci", "--no-audit", "--no-fund"), ("npm", "run"), ("--",)
)
PNPM = PackageManager(
    "pnpm-lock.yaml", ("pnpm", "install", "--frozen-lockfile"), ("pnpm", "run"), ()
)
PACKAGE_MANAGERS = (NPM, PNPM)
"""In order of precedence when a folder has more than one lockfile."""


def package_manager(folder: Path) -> PackageManager | None:
    """The package manager the folder's lockfile names, ``None`` without one."""
    return next((pm for pm in PACKAGE_MANAGERS if (folder / pm.lockfile).is_file()), None)


class NodeDependencies:
    def __init__(
        self, runner: CommandRunner = run_process, *, timeout_s: float = INSTALL_TIMEOUT_S
    ) -> None:
        self._runner = runner
        self._timeout_s = timeout_s

    def install(self, worktree: str, log_file: str) -> None:
        log = Path(log_file)
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a", encoding="utf-8") as out:
            for folder, manager in _locked_folders(Path(worktree)):
                self._install(folder, manager, out)

    def _install(self, folder: Path, manager: PackageManager, out: TextIO) -> None:
        argv = ["env", "HUSKY=0", *manager.install]
        label = " ".join(manager.install[:2])
        out.write(f"$ {' '.join(manager.install)}  (in {folder})\n")
        try:
            result = self._runner(argv, cwd=str(folder), timeout_s=self._timeout_s)
        except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
            raise DependencyError(f"{label} in {folder}: {exc}") from exc
        out.write(_output(result))
        if result.returncode != 0:
            raise DependencyError(
                f"{label} in {folder} exited {result.returncode}: {_last(result)}"
            )


class NodeE2eExecutor:
    def __init__(self, runner: CommandRunner = run_process) -> None:
        self._runner = runner

    def run(
        self, worktree: str, test_file: str, output_dir: str, *, timeout_s: float, log_file: str
    ) -> int:
        argv = self._argv(worktree, test_file, output_dir)
        log = Path(log_file)
        log.parent.mkdir(parents=True, exist_ok=True)
        try:
            result = self._runner(argv, cwd=worktree, timeout_s=timeout_s)
        except FileNotFoundError as exc:
            raise E2eRunError(f"cannot run {argv[0]}: {exc}") from exc
        except subprocess.TimeoutExpired as exc:
            log.write_text(captured_text(exc.output) + captured_text(exc.stderr), encoding="utf-8")
            raise E2eRunError(f"E2E run timed out after {timeout_s:g}s") from exc
        log.write_text(_output(result), encoding="utf-8")
        return result.returncode

    def command(self, worktree: str, test_file: str, output_dir: str) -> str:
        return " ".join(self._argv(worktree, test_file, output_dir))

    @staticmethod
    def _argv(worktree: str, test_file: str, output_dir: str) -> list[str]:
        """Raises :class:`E2eRunError` when the front has no agentic runner script."""
        root = Path(worktree)
        manager = package_manager(root) or NPM
        return [
            *manager.run, _agentic_script(root), *manager.args_separator, test_file,
            "--output", output_dir, "--video=on", "--trace=on",
        ]  # fmt: skip


def _agentic_script(root: Path) -> str:
    try:
        document: object = json.loads((root / "package.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise E2eRunError(f"cannot read the front's package.json: {exc}") from exc
    scripts = (
        cast("dict[str, object]", document).get("scripts") if isinstance(document, dict) else None
    )
    entries = cast("dict[str, object]", scripts).items() if isinstance(scripts, dict) else ()
    runners = sorted(
        name
        for name, body in entries
        if isinstance(body, str) and tuple(body.split()[:2]) == AGENTIC_RUNNER
    )
    if not runners:
        raise E2eRunError(
            f"no package.json script runs `{' '.join(AGENTIC_RUNNER)}` (the agentic "
            "E2E runner) in the front"
        )
    return PREFERRED_E2E_SCRIPT if PREFERRED_E2E_SCRIPT in runners else runners[0]


def _locked_folders(root: Path, depth: int = 0) -> Iterator[tuple[Path, PackageManager]]:
    manager = package_manager(root)
    if manager is not None:
        yield root, manager
    if depth >= _MAX_DEPTH or not root.is_dir():
        return
    for child in sorted(root.iterdir()):
        if child.is_dir() and child.name != "node_modules" and not child.name.startswith("."):
            yield from _locked_folders(child, depth + 1)


def _output(result: ProcessResult) -> str:
    return result.stdout + (f"\n--- stderr ---\n{result.stderr}" if result.stderr else "")


def _last(result: ProcessResult) -> str:
    lines = (result.stderr or result.stdout).strip().splitlines()
    return lines[-1] if lines else f"exit {result.returncode}"
