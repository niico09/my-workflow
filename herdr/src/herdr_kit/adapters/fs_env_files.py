"""Env files on the filesystem: copied into integration worktrees, never through a symlink.

Every path is opened one component at a time from ``/`` with ``O_NOFOLLOW``, so neither
a symlinked source (or source folder) nor a target folder swapped for a symlink can
redirect a read or a write. A target that already exists (file or link) is never
overwritten: ``O_CREAT | O_EXCL`` creates it, mode ``0600``. Errors carry paths and the
OS reason only, never a byte of the files.
"""

from __future__ import annotations

import contextlib
import os
import stat
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from herdr_kit.verification.application.ports import EnvFilesError, InstalledEnv
from herdr_kit.verification.domain.secrets import env_values

if TYPE_CHECKING:
    from collections.abc import Generator, Sequence

    from herdr_kit.verification.domain.env import EnvFile

_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_READ = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
_CREATE = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
MODE = 0o600


class FilesystemEnvFiles:
    def install(self, files: Sequence[EnvFile]) -> InstalledEnv:
        done: list[EnvFile] = []
        try:
            for file in files:
                _write_new(file, _read(file, file.source, "read"))
                done.append(file)
        except EnvFilesError:
            self.remove(InstalledEnv(tuple(done)))
            raise
        return InstalledEnv(tuple(done))

    def remove(self, installed: InstalledEnv) -> list[str]:
        problems: list[str] = []
        for file in installed.files:
            try:
                with _folder(file.target) as (folder, name):
                    os.unlink(name, dir_fd=folder)
            except FileNotFoundError:
                continue
            except OSError as exc:
                problems.append(f"could not remove {file.path}: {exc.strerror}")
        return problems

    def secret_values(self, installed: InstalledEnv) -> frozenset[str]:
        values: set[str] = set()
        for file in installed.files:
            data = _read(file, file.target, "read the installed copy")
            values |= env_values(data.decode("utf-8", errors="surrogateescape"))
        return frozenset(values)


@contextlib.contextmanager
def _folder(path: str) -> Generator[tuple[int, str]]:
    """An fd of ``path``'s folder, reached without following any symlink, and its name."""
    parts = PurePosixPath(path).parts
    if len(parts) < 2 or parts[0] != "/":  # noqa: PLR2004 (root plus a name)
        raise OSError(0, "not an absolute file path")
    fd = os.open("/", _DIR)
    try:
        for part in parts[1:-1]:
            child = os.open(part, _DIR, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd, parts[-1]
    finally:
        os.close(fd)


def _read(file: EnvFile, path: str, what: str) -> bytes:
    try:
        with _folder(path) as (folder, name):
            fd = os.open(name, _READ, dir_fd=folder)
    except OSError as exc:
        raise EnvFilesError(f"{file.path}: cannot {what} {path}: {exc.strerror}") from None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise EnvFilesError(f"{file.path}: {path} is not a regular file")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            return stream.read()
    except OSError as exc:
        raise EnvFilesError(f"{file.path}: cannot {what} {path}: {exc.strerror}") from None
    finally:
        os.close(fd)


def _write_new(file: EnvFile, data: bytes) -> None:
    try:
        with _folder(file.target) as (folder, name):
            try:
                fd = os.open(name, _CREATE, MODE, dir_fd=folder)
            except FileExistsError:
                raise EnvFilesError(
                    f"{file.path}: {file.target} already exists in the worktree; refusing "
                    "to overwrite it"
                ) from None
    except OSError as exc:
        raise EnvFilesError(f"{file.path}: cannot write {file.target}: {exc.strerror}") from None
    try:
        os.fchmod(fd, MODE)
        with os.fdopen(fd, "wb", closefd=False) as stream:
            stream.write(data)
    except OSError as exc:
        FilesystemEnvFiles().remove(InstalledEnv((file,)))  # no partial copy left behind
        raise EnvFilesError(f"{file.path}: cannot write {file.target}: {exc.strerror}") from None
    finally:
        os.close(fd)
