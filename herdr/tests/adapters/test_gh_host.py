"""GhCliHost: ``gh pr comment <url> --body-file <file>`` over a fake process runner."""

from __future__ import annotations

from pathlib import Path

import pytest
from support.agent_fakes import FakeCommandRunner

from herdr_kit.adapters.gh_host import GhCliHost
from herdr_kit.adapters.process import ProcessResult
from herdr_kit.verification.application.ports import GitHostError, PrHead, PrState

URL = "https://github.com/acme/be/pull/7"
OID = "4f2c" * 10


def test_the_body_goes_through_a_file_that_is_removed_afterwards() -> None:
    seen: list[str] = []

    class Reading(FakeCommandRunner):
        def __call__(self, argv, *, cwd=None, timeout_s=None):  # type: ignore[no-untyped-def]  # noqa: ANN001, ANN204
            seen.append(Path(argv[-1]).read_text(encoding="utf-8"))
            return super().__call__(argv, cwd=cwd, timeout_s=timeout_s)

    fake = Reading()

    GhCliHost(fake).comment(URL, "verification passed\n")

    argv = fake.calls[0].argv
    assert argv[:4] == ["gh", "pr", "comment", URL]
    assert argv[4] == "--body-file"
    assert seen == ["verification passed\n"]
    assert not Path(argv[5]).exists()


@pytest.mark.parametrize(
    ("runner", "message"),
    [
        (FakeCommandRunner(ProcessResult(1, "", "gh: not logged in\n")), "not logged in"),
        (FakeCommandRunner(missing_binary=True), "gh not found"),
        (FakeCommandRunner(times_out=True), "timed out"),
    ],
)
def test_failures_are_git_host_errors(runner: FakeCommandRunner, message: str) -> None:
    with pytest.raises(GitHostError, match=message):
        GhCliHost(runner).comment(URL, "body")


def test_pr_head_reads_head_base_and_state_read_only() -> None:
    out = (
        '{"headRefName": "b-part4", "baseRefName": "b-part3", "state": "OPEN", '
        f'"headRefOid": "{OID}"}}\n'
    )
    fake = FakeCommandRunner(ProcessResult(0, out, ""))

    head = GhCliHost(fake).pr_head(URL)

    assert head == PrHead("b-part4", "b-part3", PrState.OPEN, OID)
    assert fake.calls[0].argv == [
        "gh",
        "pr",
        "view",
        URL,
        "--json",
        "headRefName,baseRefName,state,headRefOid",
    ]


@pytest.mark.parametrize(
    ("runner", "message"),
    [
        (FakeCommandRunner(ProcessResult(1, "", "no pull requests found\n")), "no pull requests"),
        (FakeCommandRunner(ProcessResult(0, "not json", "")), "unexpected output"),
        (FakeCommandRunner(ProcessResult(0, '{"state": "OPEN"}', "")), "unexpected output"),
        (
            FakeCommandRunner(
                ProcessResult(0, '{"headRefName": "b", "baseRefName": "", "state": "OPEN"}', "")
            ),
            "no head or base",
        ),
        (
            FakeCommandRunner(
                ProcessResult(0, '{"headRefName": "b", "baseRefName": "m", "state": "DRAFT"}', "")
            ),
            "unexpected output",
        ),
        (
            FakeCommandRunner(
                ProcessResult(
                    0,
                    '{"headRefName": "b", "baseRefName": "m", "state": "MERGED", '
                    '"headRefOid": "-x"}',
                    "",
                )
            ),
            "no head commit",
        ),
        (FakeCommandRunner(missing_binary=True), "gh not found"),
        (FakeCommandRunner(times_out=True), "gh pr view timed out"),
    ],
)
def test_pr_head_failures_are_git_host_errors(runner: FakeCommandRunner, message: str) -> None:
    with pytest.raises(GitHostError, match=message):
        GhCliHost(runner).pr_head(URL)
