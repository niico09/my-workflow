"""FilesystemEnvFiles: allowlisted env files copied 0600 without following symlinks,
removed idempotently, and never quoted in an error."""

from __future__ import annotations

import stat
from typing import TYPE_CHECKING

import pytest

from herdr_kit.adapters.fs_env_files import FilesystemEnvFiles
from herdr_kit.verification.application.ports import EnvFilesError, InstalledEnv
from herdr_kit.verification.domain.env import EnvFile

if TYPE_CHECKING:
    from pathlib import Path

SECRET = "postgres://app:hunter2-very-secret@db/app"  # noqa: S105 (a fake secret)


@pytest.fixture
def layout(tmp_path: Path) -> tuple[Path, Path]:
    checkout, worktree = tmp_path / "Acme-be", tmp_path / "run" / "integ" / "acme-be"
    (checkout / "db").mkdir(parents=True)
    (worktree / "db").mkdir(parents=True)
    (checkout / "db" / ".env").write_text(f"DB_URL={SECRET}\nPORT=5432\n", encoding="utf-8")
    (checkout / "db" / ".env").chmod(0o644)
    return checkout, worktree


def env(checkout: Path, worktree: Path, name: str = "db/.env") -> EnvFile:
    return EnvFile(f"Acme-be/{name}", str(checkout / name), str(worktree / name))


def test_install_copies_with_mode_0600_and_remove_is_idempotent(
    layout: tuple[Path, Path],
) -> None:
    checkout, worktree = layout
    files = FilesystemEnvFiles()

    installed = files.install((env(checkout, worktree),))

    target = worktree / "db" / ".env"
    assert installed.paths == ("Acme-be/db/.env",)
    assert target.read_text(encoding="utf-8") == f"DB_URL={SECRET}\nPORT=5432\n"
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert files.secret_values(installed) == frozenset({SECRET})
    assert files.remove(installed) == []
    assert not target.exists()
    assert files.remove(installed) == []  # idempotent
    assert (checkout / "db" / ".env").exists()  # the owner's file is never touched


def test_a_missing_source_is_refused_without_installing_anything(
    layout: tuple[Path, Path],
) -> None:
    checkout, worktree = layout
    files = FilesystemEnvFiles()

    with pytest.raises(EnvFilesError, match=r"Acme-be/\.env: cannot read"):
        files.install((env(checkout, worktree), env(checkout, worktree, ".env")))

    assert not (worktree / "db" / ".env").exists()  # the first copy was rolled back


def test_a_symlinked_source_is_refused(layout: tuple[Path, Path], tmp_path: Path) -> None:
    checkout, worktree = layout
    (tmp_path / "elsewhere").write_text("X=outside-secret\n", encoding="utf-8")
    (checkout / ".env").symlink_to(tmp_path / "elsewhere")

    with pytest.raises(EnvFilesError) as caught:
        FilesystemEnvFiles().install((env(checkout, worktree, ".env"),))

    assert "outside-secret" not in str(caught.value)
    assert not (worktree / ".env").exists()


def test_a_source_in_a_symlinked_folder_is_refused(layout: tuple[Path, Path]) -> None:
    checkout, worktree = layout
    (checkout / "linked").symlink_to(checkout / "db")
    (worktree / "linked").mkdir()

    with pytest.raises(EnvFilesError, match="cannot read"):
        FilesystemEnvFiles().install((env(checkout, worktree, "linked/.env"),))


def test_a_source_that_is_not_a_regular_file_is_refused(layout: tuple[Path, Path]) -> None:
    checkout, worktree = layout
    (checkout / ".env").mkdir()

    with pytest.raises(EnvFilesError, match="not a regular file"):
        FilesystemEnvFiles().install((env(checkout, worktree, ".env"),))


def test_an_existing_target_is_never_overwritten_or_followed(
    layout: tuple[Path, Path], tmp_path: Path
) -> None:
    checkout, worktree = layout
    trap = tmp_path / "trap"
    (worktree / "db" / ".env").symlink_to(trap)

    with pytest.raises(EnvFilesError, match="already exists"):
        FilesystemEnvFiles().install((env(checkout, worktree),))

    assert not trap.exists()


def test_a_target_folder_swapped_for_a_symlink_is_refused(
    layout: tuple[Path, Path], tmp_path: Path
) -> None:
    checkout, worktree = layout
    outside = tmp_path / "outside"
    outside.mkdir()
    (worktree / "db").rmdir()
    (worktree / "db").symlink_to(outside)

    with pytest.raises(EnvFilesError, match="cannot write"):
        FilesystemEnvFiles().install((env(checkout, worktree),))

    assert list(outside.iterdir()) == []


def test_errors_never_quote_contents(layout: tuple[Path, Path]) -> None:
    checkout, worktree = layout
    (worktree / "db" / ".env").write_text("placeholder", encoding="utf-8")

    with pytest.raises(EnvFilesError) as caught:
        FilesystemEnvFiles().install((env(checkout, worktree),))

    assert SECRET not in str(caught.value)


def test_secret_values_of_nothing_installed_is_empty() -> None:
    assert FilesystemEnvFiles().secret_values(InstalledEnv(())) == frozenset()


def test_remove_reports_what_it_could_not_remove(layout: tuple[Path, Path]) -> None:
    checkout, worktree = layout
    files = FilesystemEnvFiles()
    installed = files.install((env(checkout, worktree),))
    (worktree / "db").chmod(0o500)
    try:
        problems = files.remove(installed)
    finally:
        (worktree / "db").chmod(0o700)

    assert len(problems) == 1
    assert problems[0].startswith("could not remove Acme-be/db/.env:")
    assert SECRET not in problems[0]
