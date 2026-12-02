"""PidFileRunHolders: ``<run>/orq.pid`` names the live herdr-orq working on a run."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from typing import TYPE_CHECKING

import pytest

from herdr_kit.adapters.pid_run_holders import HOLDER_FILE, PidFileRunHolders, RunHeldError
from herdr_kit.orchestration.domain.run import RunId

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

RUN = RunId.parse("20261130-180000-favoritos")
HONOURS_SIGINT = "import time\ntry:\n    time.sleep(30)\nexcept KeyboardInterrupt:\n    pass\n"
IGNORES_SIGINT = (
    "import signal, sys, time\nsignal.signal(signal.SIGINT, signal.SIG_IGN)\n"
    "print('ready', flush=True)\ntime.sleep(30)\n"
)


def holders(tmp_path: Path) -> PidFileRunHolders:
    return PidFileRunHolders(lambda run_id: tmp_path / str(run_id))


@pytest.fixture
def child() -> Iterator[list[subprocess.Popen[str]]]:
    started: list[subprocess.Popen[str]] = []
    yield started
    for process in started:
        process.kill()
        process.wait()


def spawn(started: list[subprocess.Popen[str]], code: str) -> subprocess.Popen[str]:
    process = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    started.append(process)
    return process


def test_a_claimed_run_is_held_by_this_process_until_released(tmp_path: Path) -> None:
    (tmp_path / str(RUN)).mkdir()
    registry = holders(tmp_path)

    registry.claim(RUN)

    assert registry.holder(RUN) == os.getpid()
    registry.release(RUN)
    assert registry.holder(RUN) is None
    assert not (tmp_path / str(RUN) / HOLDER_FILE).exists()


def test_a_run_never_claimed_has_no_holder(tmp_path: Path) -> None:
    assert holders(tmp_path).holder(RUN) is None


def test_a_recorded_pid_reused_by_another_process_is_not_the_holder(tmp_path: Path) -> None:
    run_dir = tmp_path / str(RUN)
    run_dir.mkdir()
    (run_dir / HOLDER_FILE).write_text(json.dumps({"pid": os.getpid(), "start": 1}))

    assert holders(tmp_path).holder(RUN) is None


def test_a_dead_holder_is_no_holder(tmp_path: Path, child: list[subprocess.Popen[str]]) -> None:
    process = spawn(child, "pass")
    process.wait()
    run_dir = tmp_path / str(RUN)
    run_dir.mkdir()
    (run_dir / HOLDER_FILE).write_text(json.dumps({"pid": process.pid, "start": 1}))

    assert holders(tmp_path).holder(RUN) is None


def test_a_run_held_by_another_live_process_cannot_be_claimed(
    tmp_path: Path, child: list[subprocess.Popen[str]]
) -> None:
    process = spawn(child, HONOURS_SIGINT)
    registry = holders(tmp_path)
    run_dir = tmp_path / str(RUN)
    run_dir.mkdir()
    start = registry.start_time(process.pid)
    (run_dir / HOLDER_FILE).write_text(json.dumps({"pid": process.pid, "start": start}))

    with pytest.raises(RunHeldError, match=str(process.pid)):
        registry.claim(RUN)


def test_release_leaves_another_process_claim_alone(
    tmp_path: Path, child: list[subprocess.Popen[str]]
) -> None:
    process = spawn(child, HONOURS_SIGINT)
    registry = holders(tmp_path)
    run_dir = tmp_path / str(RUN)
    run_dir.mkdir()
    record = json.dumps({"pid": process.pid, "start": registry.start_time(process.pid)})
    (run_dir / HOLDER_FILE).write_text(record)

    registry.release(RUN)

    assert (run_dir / HOLDER_FILE).read_text() == record


def test_an_interrupted_holder_that_honours_sigint_is_gone(
    tmp_path: Path, child: list[subprocess.Popen[str]]
) -> None:
    process = spawn(child, HONOURS_SIGINT)
    registry = holders(tmp_path)

    registry.interrupt(process.pid)

    assert registry.wait_gone(process.pid, 10.0)


def test_a_holder_that_ignores_sigint_outlives_the_wait(
    tmp_path: Path, child: list[subprocess.Popen[str]]
) -> None:
    process = spawn(child, IGNORES_SIGINT)
    assert process.stdout is not None
    assert process.stdout.readline().strip() == "ready"
    registry = holders(tmp_path)

    registry.interrupt(process.pid)

    assert not registry.wait_gone(process.pid, 0.3)
    assert process.poll() is None


def test_interrupting_a_process_that_already_exited_is_harmless(
    tmp_path: Path, child: list[subprocess.Popen[str]]
) -> None:
    process = spawn(child, "pass")
    process.wait()
    registry = holders(tmp_path)

    registry.interrupt(process.pid)

    assert registry.wait_gone(process.pid, 0.1)
