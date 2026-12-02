"""ClientUpStack: qa-lab's client-up.sh driven over a fake process runner."""

from __future__ import annotations

import json
import socket
import subprocess
from typing import TYPE_CHECKING

import pytest
from support.agent_fakes import FakeCommandRunner

from herdr_kit.adapters.client_up_stack import ClientUpStack, tcp_port_busy
from herdr_kit.adapters.process import ProcessResult
from herdr_kit.verification.application.ports import PortsBusyError, StackError, StackRequest

if TYPE_CHECKING:
    from pathlib import Path

MANIFEST = {
    "project": "acme",
    "repos": {"be": {"local": "/home/u/Acme-be"}, "fe": {"local": "/home/u/Acme-fe"}},
    "services": [
        {"id": "pg", "kind": "docker-compose", "cwd": "{repo.be.local}"},
        {"id": "emu", "kind": "process", "health": {"url": "http://localhost:4000"},
         "ports_detail": {"auth": 9099}},
    ],
    "users": [{"role": "Cliente", "email": "a@b.test", "password": "secret"}],
    "report_dir": "reports/acme",
}  # fmt: skip
READY = "logs: /h/reports/acme/logs/x\nstack ready (background processes kept on exit)\n"


def harness(tmp_path: Path) -> StackRequest:
    root = tmp_path / "qa"
    (root / "manifests").mkdir(parents=True)
    (root / "manifests" / "acme.json").write_text(json.dumps(MANIFEST), encoding="utf-8")
    return StackRequest(
        harness_dir=str(root),
        client="acme",
        up_script="scripts/client-up.sh",
        locals={"be": "/run/integ/acme-be", "fe": "/run/integ/acme-fe"},
        project="herdr-021509",
        log_file=str(tmp_path / "evidence" / "stack" / "client-up.log"),
        timeout_s=900.0,
    )


def test_prepare_points_the_manifest_copy_at_the_integration(tmp_path: Path) -> None:
    request = harness(tmp_path)

    ClientUpStack(FakeCommandRunner(), port_busy=lambda _port: False).prepare(request)

    written = json.loads((tmp_path / "qa" / "manifests" / "acme.json").read_text())
    assert written["repos"]["be"]["local"] == "/run/integ/acme-be"
    assert written["repos"]["fe"]["local"] == "/run/integ/acme-fe"
    assert written["users"] == MANIFEST["users"]


def test_prepare_names_the_busy_ports(tmp_path: Path) -> None:
    busy = {4000, 9099}

    with pytest.raises(PortsBusyError, match=r"port\(s\) 4000, 9099 already in use"):
        ClientUpStack(FakeCommandRunner(), port_busy=busy.__contains__).prepare(harness(tmp_path))


def test_a_missing_manifest_is_a_stack_error(tmp_path: Path) -> None:
    request = harness(tmp_path)
    (tmp_path / "qa" / "manifests" / "acme.json").unlink()

    with pytest.raises(StackError, match=r"acme\.json"):
        ClientUpStack(FakeCommandRunner(), port_busy=lambda _p: False).prepare(request)


def test_start_runs_the_harness_kept_and_isolated_and_logs_its_output(tmp_path: Path) -> None:
    request = harness(tmp_path)
    fake = FakeCommandRunner(ProcessResult(0, READY, "warn\n"))

    ClientUpStack(fake, port_busy=lambda _p: False).start(request)

    call = fake.calls[0]
    assert call.argv == [
        "env", "COMPOSE_PROJECT_NAME=herdr-021509",
        "bash", "scripts/client-up.sh", "acme", "--keep",
    ]  # fmt: skip
    assert (call.cwd, call.timeout_s) == (request.harness_dir, 900.0)
    log = (tmp_path / "evidence" / "stack" / "client-up.log").read_text()
    assert "stack ready" in log
    assert "warn" in log


@pytest.mark.parametrize(
    ("result", "message"),
    [
        (ProcessResult(1, "[2/3] bootstrapSteps\n  step FAILED\n", ""), "exited 1"),
        (ProcessResult(0, "[1/3] services\n", ""), "never reported 'stack ready'"),
    ],
)
def test_start_fails_unless_the_harness_reports_ready(
    tmp_path: Path, result: ProcessResult, message: str
) -> None:
    with pytest.raises(StackError, match=message):
        ClientUpStack(FakeCommandRunner(result), port_busy=lambda _p: False).start(
            harness(tmp_path)
        )


def test_a_harness_that_hangs_is_a_stack_error_with_its_partial_log(tmp_path: Path) -> None:
    request = harness(tmp_path)

    class Hanging(FakeCommandRunner):
        def __call__(self, argv, *, cwd=None, timeout_s=None):  # type: ignore[no-untyped-def]  # noqa: ANN001, ANN204
            raise subprocess.TimeoutExpired(list(argv), timeout_s or 0, output=b"[1/3] services\n")

    with pytest.raises(StackError, match="not ready after 900s"):
        ClientUpStack(Hanging(), port_busy=lambda _p: False).start(request)
    assert "[1/3] services" in (tmp_path / "evidence" / "stack" / "client-up.log").read_text()


def test_stop_kills_the_recorded_pids_and_downs_the_compose_project(tmp_path: Path) -> None:
    request = harness(tmp_path)
    stack = ClientUpStack(FakeCommandRunner(), port_busy=lambda _p: False)
    stack.prepare(request)
    logs = tmp_path / "qa" / "reports" / "acme" / "logs" / "20261127-021509"
    logs.mkdir(parents=True)
    (logs / "emu.pid").write_text("4242\n", encoding="utf-8")
    (logs / "junk.pid").write_text("not-a-pid\n", encoding="utf-8")
    fake = FakeCommandRunner()

    notes = ClientUpStack(fake, port_busy=lambda _p: False).stop(request)

    assert [c.argv for c in fake.calls] == [
        ["pkill", "-TERM", "-P", "4242"],
        ["kill", "4242"],
        ["env", "COMPOSE_PROJECT_NAME=herdr-021509", "docker", "compose", "down", "-v"],
    ]
    assert fake.calls[2].cwd == "/run/integ/acme-be"
    assert notes == [f"{logs / 'junk.pid'}: not a pid"]
    assert ClientUpStack(fake).logs_dir(request) == str(
        tmp_path / "qa" / "reports" / "acme" / "logs"
    )


def test_a_failed_compose_down_is_a_note(tmp_path: Path) -> None:
    request = harness(tmp_path)
    fake = FakeCommandRunner(ProcessResult(1, "", "no such project"))

    notes = ClientUpStack(fake, port_busy=lambda _p: False).stop(request)

    assert notes == ["docker compose down in /run/integ/acme-be: no such project"]


def test_tcp_port_busy_sees_a_listening_socket() -> None:
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        port = server.getsockname()[1]
        assert tcp_port_busy(port)
    assert not tcp_port_busy(port)
