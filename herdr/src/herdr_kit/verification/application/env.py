"""``EnvSession``: the allowlisted env files of one verification, present only while
the stack and the deterministic E2E run need them, and everything they hold redacted.

The session installs and removes as often as the flow asks (the repair round runs
without them), remembers every value it ever installed, and redacts text with them.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from herdr_kit.verification.domain.secrets import redact

if TYPE_CHECKING:
    from herdr_kit.verification.application.ports import EnvFiles, InstalledEnv
    from herdr_kit.verification.domain.env import EnvFile


class EnvSession:
    def __init__(self, port: EnvFiles, files: tuple[EnvFile, ...]) -> None:
        self._port = port
        self._files = files
        self._installed: InstalledEnv | None = None
        self._secrets: frozenset[str] = frozenset()

    @property
    def paths(self) -> tuple[str, ...]:
        """The allowlisted names (relative to the parent), installed or not."""
        return tuple(f.path for f in self._files)

    @property
    def secrets(self) -> frozenset[str]:
        return self._secrets

    def install(self) -> None:
        """Put every file in place (nothing to do without an allowlist).

        Raises:
            EnvFilesError: a file could not be installed or read back; nothing stays.
        """
        if not self._files or self._installed is not None:
            return
        installed = self._port.install(self._files)
        self._installed = installed
        try:
            self._secrets |= self._port.secret_values(installed)
        except BaseException:
            self.remove()
            raise

    def remove(self) -> list[str]:
        """Take the files away (idempotent); returns the problems, never raises."""
        if self._installed is None:
            return []
        installed, self._installed = self._installed, None
        return self._port.remove(installed)

    def redact(self, text: str) -> str:
        return redact(text, self._secrets)
