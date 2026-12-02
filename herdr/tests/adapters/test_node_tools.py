"""NodeE2eExecutor and NodeDependencies over a fake process runner."""

from __future__ import annotations

import json
import subprocess
from typing import TYPE_CHECKING

import pytest
from support.agent_fakes import FakeCommandRunner

from herdr_kit.adapters.node_tools import NodeDependencies, NodeE2eExecutor
from herdr_kit.adapters.process import ProcessResult
from herdr_kit.verification.application.ports import DependencyError, E2eRunError

if TYPE_CHECKING:
    from pathlib import Path

TEST = "tests/fav.e2e.ts"
OUT = ".e2e/herdr-fav"
ARTIFACTS = [TEST, "--output", OUT, "--video=on", "--trace=on"]


def _front(root: Path, scripts: dict[str, str], lockfile: str = "package-lock.json") -> str:
    root.mkdir(parents=True, exist_ok=True)
    (root / "package.json").write_text(json.dumps({"scripts": scripts}), encoding="utf-8")
    (root / lockfile).write_text("{}", encoding="utf-8")
    return str(root)


def test_e2e_runs_one_file_with_artifacts_and_returns_the_exit_code(tmp_path: Path) -> None:
    front = _front(tmp_path / "fe", {"test:e2e": "e2e run"})
    fake = FakeCommandRunner(ProcessResult(1, "1 failed\n", "boom\n"))
    log = tmp_path / "evidence" / "e2e" / "run.log"

    code = NodeE2eExecutor(fake).run(front, TEST, OUT, timeout_s=600.0, log_file=str(log))

    assert code == 1
    assert fake.calls[0].argv == ["npm", "run", "test:e2e", "--", *ARTIFACTS]
    assert (fake.calls[0].cwd, fake.calls[0].timeout_s) == (front, 600.0)
    assert "1 failed" in log.read_text()
    assert "boom" in log.read_text()
    assert NodeE2eExecutor(fake).command(front, TEST, OUT) == (
        f"npm run test:e2e -- {TEST} --output {OUT} --video=on --trace=on"
    )


def test_e2e_uses_the_script_that_runs_the_agentic_runner(tmp_path: Path) -> None:
    front = _front(
        tmp_path / "fe",
        {"test:e2e": "playwright test", "test:e2e:agentic": "e2e run", "lint": "eslint ."},
    )
    fake = FakeCommandRunner(ProcessResult(0, "", ""))

    NodeE2eExecutor(fake).run(front, TEST, OUT, timeout_s=60.0, log_file=str(tmp_path / "l"))

    assert fake.calls[0].argv == ["npm", "run", "test:e2e:agentic", "--", *ARTIFACTS]


def test_e2e_in_a_pnpm_front_runs_through_pnpm(tmp_path: Path) -> None:
    front = _front(tmp_path / "fe", {"test:e2e": "e2e run"}, lockfile="pnpm-lock.yaml")

    assert NodeE2eExecutor(FakeCommandRunner()).command(front, TEST, OUT) == (
        f"pnpm run test:e2e {TEST} --output {OUT} --video=on --trace=on"
    )


@pytest.mark.parametrize(
    "scripts", [{"test:e2e": "playwright test"}, {}, {"e2e": "npx e2e explore"}]
)
def test_a_front_without_an_agentic_runner_script_is_an_error(
    tmp_path: Path, scripts: dict[str, str]
) -> None:
    front = _front(tmp_path / "fe", scripts)
    fake = FakeCommandRunner()

    with pytest.raises(E2eRunError, match=r"no package\.json script runs `e2e run`"):
        NodeE2eExecutor(fake).command(front, TEST, OUT)
    assert fake.calls == []


def test_a_front_without_a_readable_package_json_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(E2eRunError, match=r"package\.json"):
        NodeE2eExecutor(FakeCommandRunner()).command(str(tmp_path), TEST, OUT)


@pytest.mark.parametrize(
    "failure", [FileNotFoundError("npm"), subprocess.TimeoutExpired(["npm"], 600.0)]
)
def test_e2e_that_cannot_run_or_hangs_is_an_error(tmp_path: Path, failure: Exception) -> None:
    class Failing(FakeCommandRunner):
        def __call__(self, *args: object, **kwargs: object) -> ProcessResult:  # type: ignore[override]
            raise failure

    front = _front(tmp_path / "fe", {"test:e2e": "e2e run"})
    with pytest.raises(E2eRunError):
        NodeE2eExecutor(Failing()).run(
            front, TEST, OUT, timeout_s=600.0, log_file=str(tmp_path / "run.log")
        )


def test_dependencies_are_installed_wherever_a_lockfile_is(tmp_path: Path) -> None:
    worktree = tmp_path / "be"
    for folder in ("", "db", "functions", "node_modules/pkg", ".git/x", "docs/deep/er"):
        (worktree / folder).mkdir(parents=True, exist_ok=True)
    for folder in ("", "db", "functions", "node_modules/pkg", "docs/deep/er"):
        (worktree / folder / "package-lock.json").write_text("{}", encoding="utf-8")
    fake = FakeCommandRunner(ProcessResult(0, "added 10 packages\n", ""))
    log = tmp_path / "install.log"

    NodeDependencies(fake).install(str(worktree), str(log))

    assert [c.cwd for c in fake.calls] == [
        str(worktree),
        str(worktree / "db"),
        str(worktree / "functions"),
    ]
    assert fake.calls[0].argv == ["env", "HUSKY=0", "npm", "ci", "--no-audit", "--no-fund"]
    assert log.read_text().count("added 10 packages") == 3


def test_a_pnpm_lockfile_installs_with_pnpm(tmp_path: Path) -> None:
    (tmp_path / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'\n", encoding="utf-8")
    fake = FakeCommandRunner(ProcessResult(0, "Done\n", ""))

    NodeDependencies(fake).install(str(tmp_path), str(tmp_path / "install.log"))

    assert [c.argv for c in fake.calls] == [
        ["env", "HUSKY=0", "pnpm", "install", "--frozen-lockfile"]
    ]
    assert fake.calls[0].cwd == str(tmp_path)


def test_a_folder_with_both_lockfiles_installs_once_with_npm(tmp_path: Path) -> None:
    for lockfile in ("package-lock.json", "pnpm-lock.yaml"):
        (tmp_path / lockfile).write_text("{}", encoding="utf-8")
    fake = FakeCommandRunner(ProcessResult(0, "", ""))

    NodeDependencies(fake).install(str(tmp_path), str(tmp_path / "install.log"))

    assert [c.argv[2:4] for c in fake.calls] == [["npm", "ci"]]


def test_a_failed_install_names_the_folder(tmp_path: Path) -> None:
    (tmp_path / "package-lock.json").write_text("{}", encoding="utf-8")
    fake = FakeCommandRunner(ProcessResult(1, "", "npm ERR! peer dep\n"))

    with pytest.raises(DependencyError, match=r"npm ci in .* exited 1: npm ERR! peer dep"):
        NodeDependencies(fake).install(str(tmp_path), str(tmp_path / "install.log"))


def test_a_worktree_without_lockfile_installs_nothing(tmp_path: Path) -> None:
    fake = FakeCommandRunner()

    NodeDependencies(fake).install(str(tmp_path), str(tmp_path / "install.log"))

    assert fake.calls == []
