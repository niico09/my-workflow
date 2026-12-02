"""Keeping .herdr/ out of the parent's git status through .git/info/exclude."""

from __future__ import annotations

from dataclasses import dataclass, field

from herdr_kit.workspace.application.local_exclude import (
    OUTPUTS_PATTERN,
    ExcludeState,
    exclude_outputs,
)


@dataclass
class FakeExcludeFile:
    path: str | None = "/work/Acme/.git/info/exclude"
    lines: list[str] = field(default_factory=list)
    appended: list[str] = field(default_factory=list)

    def location(self) -> str | None:
        return self.path

    def read_lines(self) -> list[str]:
        return list(self.lines)

    def append_line(self, line: str) -> None:
        self.appended.append(line)
        self.lines.append(line)


def test_outside_a_git_work_tree_nothing_is_touched() -> None:
    file = FakeExcludeFile(path=None)

    result = exclude_outputs(file)

    assert result.state is ExcludeState.NOT_A_REPO
    assert file.appended == []


def test_the_pattern_is_appended_once() -> None:
    file = FakeExcludeFile(lines=["# git ls-files --others --exclude-from=.git/info/exclude"])

    first = exclude_outputs(file)
    second = exclude_outputs(file)

    assert OUTPUTS_PATTERN == ".herdr/"
    assert (first.state, first.location) == (ExcludeState.ADDED, file.path)
    assert second.state is ExcludeState.PRESENT
    assert file.appended == [".herdr/"]


def test_equivalent_existing_patterns_count_as_present() -> None:
    for line in ("/.herdr/", ".herdr", "  .herdr/  ", "/.herdr"):
        file = FakeExcludeFile(lines=[line])
        assert exclude_outputs(file).state is ExcludeState.PRESENT
        assert file.appended == []
