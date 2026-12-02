"""A sandboxed filesystem + PATH in which a herdr-flow implementation can run safely.

* ``--config`` and ``--state-dir`` point into the sandbox root; ``HOME`` and the XDG
  directories do too, so the user's real ``~/.config/herdr`` and
  ``~/.local/state/herdr`` are never read or written;
* a recording fake shadows ``herdr``, ``herdr-layout``, ``herdr-flow``, ``gh``,
  ``systemd-run`` and ``systemctl`` at the front of ``PATH``. It appends its argv to a
  JSON-lines log and answers from canned rules (exit 97 when no rule matches), so no
  real multiplexer, GitHub remote or systemd unit is ever touched;
* ``git`` is the real binary, used only on throwaway repositories inside the sandbox
  with global and system git config disabled.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PACKAGE_ENTRY = "herdr_kit.cli.flow"
PACKAGE_COMMAND = (sys.executable, "-m", PACKAGE_ENTRY)
FAKED_TOOLS = ("herdr", "herdr-layout", "herdr-flow", "gh", "systemd-run", "systemctl")

FAKE_TOOL_SOURCE = """\
import json, os, sys
tool = os.path.basename(sys.argv[0])
argv = sys.argv[1:]
with open(os.environ["FAKE_TOOL_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps({"tool": tool, "argv": argv}) + "\\n")
rules = []
path = os.environ.get("FAKE_TOOL_RULES")
if path and os.path.exists(path):
    with open(path, encoding="utf-8") as fh:
        rules = json.load(fh)
for rule in rules:
    prefix = rule.get("prefix", [])
    if rule["tool"] == tool and argv[: len(prefix)] == prefix:
        sys.stdout.write(rule.get("stdout", ""))
        sys.stderr.write(rule.get("stderr", ""))
        sys.exit(rule.get("rc", 0))
sys.stderr.write(f"fake {tool}: no canned response for {argv}\\n")
sys.exit(97)
"""


@dataclass
class Sandbox:
    """An isolated filesystem + PATH in which a herdr-flow implementation can run safely."""

    root: Path
    command: tuple[str, ...]
    """argv prefix that runs the herdr-flow implementation under test."""
    config_path: Path = field(init=False)
    state_dir: Path = field(init=False)
    checkout: Path = field(init=False)
    bin_dir: Path = field(init=False)
    log_path: Path = field(init=False)
    rules_path: Path = field(init=False)
    env: dict[str, str] = field(init=False)
    _rules: list[dict[str, Any]] = field(init=False, default_factory=list)

    def __post_init__(self) -> None:
        self.config_path = self.root / "config" / "flow.json"
        self.state_dir = self.root / "state" / "herdr" / "flow"
        self.checkout = self.root / "checkout"
        self.bin_dir = self.root / "bin"
        self.log_path = self.root / "fake-tools.jsonl"
        self.rules_path = self.root / "fake-rules.json"
        for directory in (self.config_path.parent, self.checkout, self.bin_dir):
            directory.mkdir(parents=True, exist_ok=True)
        self.log_path.touch()
        self._install_fakes()
        git = shutil.which("git")
        if git is None:
            raise RuntimeError("git is required by the characterization suite")
        self.env = {
            "PATH": os.pathsep.join([str(self.bin_dir), str(Path(git).parent)]),
            "HOME": str(self.root / "home"),
            "XDG_STATE_HOME": str(self.root / "state"),
            "XDG_CONFIG_HOME": str(self.root / "config-home"),
            "LANG": "C.UTF-8",
            "NO_COLOR": "1",
            "COLUMNS": "100",
            "PYTHONDONTWRITEBYTECODE": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.invalid",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.invalid",
            "FAKE_TOOL_LOG": str(self.log_path),
            "FAKE_TOOL_RULES": str(self.rules_path),
        }
        self.write_config(default_config(self.checkout))

    def _install_fakes(self) -> None:
        script = self.bin_dir / "_fake_tool.py"
        script.write_text(f"#!{sys.executable}\n{FAKE_TOOL_SOURCE}", encoding="utf-8")
        script.chmod(0o755)
        for tool in FAKED_TOOLS:
            (self.bin_dir / tool).symlink_to(script)

    def write_config(self, config: dict[str, Any]) -> None:
        self.config_path.write_text(json.dumps(config), encoding="utf-8")

    def respond(
        self, tool: str, prefix: list[str], *, rc: int = 0, stdout: str = "", stderr: str = ""
    ) -> None:
        """Add a canned answer; the first rule whose argv prefix matches wins."""
        self._rules.append(
            {"tool": tool, "prefix": prefix, "rc": rc, "stdout": stdout, "stderr": stderr}
        )
        self.rules_path.write_text(json.dumps(self._rules), encoding="utf-8")

    def calls(self, tool: str | None = None) -> list[list[str]]:
        rows = [json.loads(line) for line in self.log_path.read_text().splitlines() if line]
        return [row["argv"] for row in rows if tool is None or row["tool"] == tool]

    def run(
        self, *args: str, stdin: str | None = None, global_opts: bool = True
    ) -> subprocess.CompletedProcess[str]:
        """Run the legacy CLI. ``global_opts`` prepends the sandbox --config/--state-dir."""
        prefix = (
            ["--config", str(self.config_path), "--state-dir", str(self.state_dir)]
            if global_opts
            else []
        )
        return subprocess.run(
            [*self.command, *prefix, *args],
            input=stdin,
            capture_output=True,
            text=True,
            env=self.env,
            cwd=self.root,
            timeout=30,
            check=False,
        )

    def flow_dir(self, key: str) -> Path:
        return self.state_dir / key

    def git_repo(self, name: str = "repo") -> Path:
        """A local repository with one commit and one uncommitted change."""
        repo = self.root / name
        repo.mkdir()
        self.git(repo, "init", "-q", "-b", "main")
        (repo / "app.txt").write_text("one\n", encoding="utf-8")
        self.git(repo, "add", "-A")
        self.git(repo, "commit", "-q", "-m", "init")
        (repo / "app.txt").write_text("one\ntwo\n", encoding="utf-8")
        return repo

    def git(self, repo: Path, *args: str) -> str:
        proc = subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            env=self.env,
            check=True,
        )
        return proc.stdout


def default_config(checkout: Path) -> dict[str, Any]:
    return {
        "defaults": {"max_rounds": 2, "timeout_ms": 900000, "agent_kind": "pi"},
        "repos": {
            "demo": {
                "worker": "demo-dev",
                "gates": {"qa": "demo-qa", "review": "demo-rev"},
                "workspace": "Demo",
                "layout": "demo-layout",
                "path": str(checkout),
            },
        },
        "parents": {
            "acme": {
                "workspace": "Acme",
                "layout": "acme-layout",
                "orchestrator": "acme-orq",
                "path": "/work/acme",
                "back": "demo",
                "front": "demo#2",
            },
        },
    }
