"""The E2E agent's sandbox: bubblewrap around the agent CLI, fail closed.

Inside, the agent sees the system read-only (``/usr``, ``/etc`` for DNS and TLS, the
``/bin``/``/lib`` links), fresh ``/proc``, ``/dev`` and ``/tmp``, an empty tmpfs
``$HOME``, read-only the runtimes it needs (pi's install, node) and an allowlist of
pi's own state (:data:`PI_STATE`: no sessions, no MCP credentials), and exactly one
writable folder: the frontend's integration worktree, at its own path, or only some
subfolders of it (``writable``: the E2E agent gets ``tests/``, so it cannot touch
``node_modules``, configs, app code or the worktree's ``.git`` file). The owner's
repos, the rest of ``$HOME`` and every other run stay invisible. All namespaces but
the network are unshared, the environment is cleared (only :data:`PASS_ENV` and a
fixed ``HOME``/``PATH`` go in) and the agent dies with its parent.

Fail closed: a missing ``bwrap``, an undetectable runtime, an unsafe worktree or a
sandbox that does not start raise :class:`SandboxError` (and, through
:class:`SandboxedRunner`, :class:`AgentSandboxUnavailable`). Nothing ever runs the
agent without the sandbox; there is no override.
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from herdr_kit.adapters.process import run_process
from herdr_kit.shared.ports.agent_runner import AgentSandboxUnavailable

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from herdr_kit.adapters.process import CommandRunner, ProcessResult
    from herdr_kit.shared.ports.agent_runner import AgentRequest, AgentResult, AgentRunner

BWRAP = "/usr/bin/bwrap"
SYSTEM = ("/usr", "/etc")
OPTIONAL_SYSTEM = ("/run/systemd/resolve",)
"""systemd-resolved's socket and stub config, for name resolution where it is used."""
ROOT_LINKS = ("/bin", "/sbin", "/lib", "/lib64", "/lib32")
PI_STATE = (
    "bin",
    "install",
    "npm",
    "extensions",
    "AGENTS.md",
    "settings.json",
    "models-store.json",
    "auth.json",
)
"""What of ``~/.pi/agent`` pi gets (read-only): its launcher, releases, packages and
extensions, settings, model catalog and provider login. Never its sessions (other
projects' conversations), MCP config or MCP credentials."""
PASS_ENV = ("LANG", "LC_ALL", "LC_CTYPE", "TERM", "TZ")
SANDBOX_TMP = "/tmp"  # noqa: S108 (a fresh tmpfs inside the sandbox)


class SandboxError(Exception):
    """The sandbox cannot be set up or did not start; nothing ran."""


@dataclass(frozen=True, slots=True)
class SandboxLayout:
    """What the sandbox shows of the host (every path at its own location)."""

    home: str
    system: tuple[str, ...]
    """Read-only system folders."""
    optional_system: tuple[str, ...]
    """Read-only when they exist."""
    symlinks: tuple[tuple[str, str], ...]
    """``(target, link)``: the host's merged-``/usr`` links (``usr/bin`` -> ``/bin``)."""
    readonly: tuple[str, ...]
    """Read-only files and folders under ``home`` or elsewhere (runtimes, pi state)."""
    path: str
    """``PATH`` inside the sandbox."""


def detect_layout(home: str, *, which: Callable[[str], str | None] = shutil.which) -> SandboxLayout:
    """The layout pi needs on this host.

    Raises:
        SandboxError: ``pi`` is not on ``PATH``.
    """
    pi = which("pi")
    if pi is None:
        raise SandboxError("pi is not on PATH")
    system: list[str] = list(SYSTEM)
    symlinks: list[tuple[str, str]] = []
    for link in ROOT_LINKS:
        host = Path(link)
        if host.is_symlink():
            symlinks.append((str(host.readlink()), link))
        elif host.is_dir():
            system.append(link)
    state_root = PurePosixPath(home) / ".pi" / "agent"
    readonly = [str(state_root / n) for n in PI_STATE if os.path.lexists(state_root / n)]
    real_pi = PurePosixPath(os.path.realpath(pi))
    path = [str(real_pi.parent)]
    _add_runtime(readonly, system, _package_root(real_pi))
    node = which("node")
    if node is not None:
        real_node = PurePosixPath(os.path.realpath(node))
        path.append(str(real_node.parent))
        _add_runtime(readonly, system, real_node.parent.parent)
    path += ["/usr/local/bin", "/usr/bin", "/bin"]
    return SandboxLayout(
        home=home,
        system=tuple(system),
        optional_system=OPTIONAL_SYSTEM,
        symlinks=tuple(symlinks),
        readonly=tuple(readonly),
        path=":".join(dict.fromkeys(path)),
    )


def _package_root(executable: PurePosixPath) -> PurePosixPath:
    """The folder a CLI needs: its ``node_modules`` when it lives in one, else its own."""
    parts = executable.parts
    if "node_modules" in parts:
        return PurePosixPath(*parts[: parts.index("node_modules") + 1])
    return executable.parent


def _add_runtime(readonly: list[str], system: list[str], folder: PurePosixPath) -> None:
    covered = [*system, *readonly]
    if not any(folder.is_relative_to(p) for p in covered):
        readonly.append(str(folder))


class BwrapSandbox:
    """A :class:`CommandRunner` that runs every command inside bubblewrap, with ``cwd``
    as the only writable folder, or only its ``writable`` subfolders (relative paths,
    created on the host when missing, never links)."""

    def __init__(
        self,
        layout: Callable[[], SandboxLayout],
        runner: CommandRunner = run_process,
        *,
        bwrap: str = BWRAP,
        environ: Mapping[str, str] | None = None,
        writable: Sequence[str] = (),
    ) -> None:
        """Raises ``ValueError`` when a ``writable`` entry could leave the worktree."""
        for sub in writable:
            parts = PurePosixPath(sub).parts
            if (
                not parts
                or PurePosixPath(sub).is_absolute()
                or any(p in {".", ".."} for p in parts)
            ):
                raise ValueError(f"writable subfolder {sub!r} must be a plain relative path")
        self._writable = tuple(writable)
        self._layout_source = layout
        self._layout: SandboxLayout | None = None
        self._runner = runner
        self._bwrap = bwrap
        self._environ = environ

    def layout(self) -> SandboxLayout:
        """Raises :class:`SandboxError` when it cannot be detected."""
        if self._layout is None:
            self._layout = self._layout_source()
        return self._layout

    def check(self, worktree: str) -> None:
        """Refuse to start without ``bwrap``, a layout, or a safe worktree.

        Raises:
            SandboxError: why the sandbox cannot run.
        """
        if not os.access(self._bwrap, os.X_OK):
            raise SandboxError(
                f"bubblewrap is not installed at {self._bwrap}; the E2E agent only runs sandboxed"
            )
        _check_worktree(worktree, self.layout())
        for sub in self._writable:
            _prepare_writable(worktree, sub)

    def argv(self, worktree: str, command: Sequence[str]) -> list[str]:
        layout = self.layout()
        argv = [self._bwrap, "--die-with-parent", "--unshare-all", "--share-net"]
        argv += ["--unshare-user", "--disable-userns", "--new-session", "--clearenv"]
        for folder in layout.system:
            argv += ["--ro-bind", folder, folder]
        for folder in layout.optional_system:
            argv += ["--ro-bind-try", folder, folder]
        for target, link in layout.symlinks:
            argv += ["--symlink", target, link]
        argv += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", SANDBOX_TMP]
        argv += ["--tmpfs", layout.home]
        for path in layout.readonly:
            argv += ["--ro-bind", path, path]
        if self._writable:
            argv += ["--ro-bind", worktree, worktree]
            for sub in self._writable:
                inside = str(PurePosixPath(worktree) / sub)
                argv += ["--bind", inside, inside]
        else:
            argv += ["--bind", worktree, worktree]
        argv += ["--chdir", worktree]
        env = {"HOME": layout.home, "PATH": layout.path, "TMPDIR": SANDBOX_TMP, "PI_OFFLINE": "1"}
        source = os.environ if self._environ is None else self._environ
        env |= {name: source[name] for name in PASS_ENV if name in source}
        for name, value in env.items():
            argv += ["--setenv", name, value]
        return [*argv, "--", *command]

    def __call__(
        self, argv: Sequence[str], *, cwd: str | None = None, timeout_s: float | None = None
    ) -> ProcessResult:
        """Run ``argv`` sandboxed in ``cwd``.

        Raises:
            SandboxError: see :meth:`check`; or bwrap itself failed to start the sandbox.
            subprocess.TimeoutExpired: ``timeout_s`` elapsed.
        """
        if cwd is None:
            raise SandboxError("a sandboxed command needs a working directory to bind")
        self.check(cwd)
        try:
            result = self._runner(self.argv(cwd, argv), cwd=cwd, timeout_s=timeout_s)
        except FileNotFoundError as exc:
            raise SandboxError(f"bubblewrap could not be run: {exc}") from exc
        if result.returncode != 0 and result.stderr.lstrip().startswith("bwrap:"):
            first = result.stderr.strip().splitlines()[0]
            raise SandboxError(f"the sandbox did not start: {first}")
        return result


def _check_worktree(worktree: str, layout: SandboxLayout) -> None:
    path = PurePosixPath(worktree)
    if not path.is_absolute():
        raise SandboxError(f"the worktree {worktree!r} is not an absolute path")
    if not Path(worktree).is_dir() or os.path.realpath(worktree) != os.path.normpath(worktree):
        raise SandboxError(f"the worktree {worktree} is not a real folder (missing or a link)")
    shadowed = [*layout.system, *layout.readonly, "/proc", "/dev"]
    for other in [layout.home, SANDBOX_TMP, *shadowed]:
        inside = other in shadowed and path.is_relative_to(other)
        if PurePosixPath(other).is_relative_to(path) or inside:
            raise SandboxError(f"the worktree {worktree} overlaps {other}; refusing to bind it")


def _prepare_writable(worktree: str, sub: str) -> None:
    """Create ``worktree/sub`` when missing; refuse it unless it is a real folder
    (a link would bind whatever it points to writable)."""
    target = Path(worktree) / sub
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise SandboxError(f"the writable folder {target} cannot be created: {exc}") from exc
    if not target.is_dir() or os.path.realpath(target) != os.path.normpath(target):
        raise SandboxError(f"the writable folder {target} is not a real folder (a link?)")


class SandboxedRunner:
    """An :class:`AgentRunner` whose agent CLI runs only inside ``sandbox``.

    ``inner`` must run its commands through ``sandbox`` (``PiCliRunner(sandbox)``);
    :func:`sandboxed_pi` builds the pair.
    """

    def __init__(self, inner: AgentRunner, sandbox: BwrapSandbox) -> None:
        self._inner = inner
        self._sandbox = sandbox

    @property
    def backend(self) -> str:
        return self._inner.backend

    @property
    def supports_path_denies(self) -> bool:
        return False

    def run(self, request: AgentRequest) -> AgentResult:
        """Raises :class:`AgentSandboxUnavailable` when the sandbox cannot run (the agent
        did not run), and whatever ``inner`` raises otherwise."""
        try:
            self._sandbox.check(request.cwd)
            return self._inner.run(request)
        except SandboxError as exc:
            raise AgentSandboxUnavailable(
                f"{self.backend}: sandbox unavailable ({exc}); the agent did not run"
            ) from exc


def sandboxed_pi(
    *,
    model: str | None,
    timeout_s: float,
    home: str | None = None,
    writable: Sequence[str] = (),
) -> SandboxedRunner:
    """pi, sandboxed: the E2E agent herdr-orq runs (layout detected on first use);
    ``writable`` limits what of the worktree it may write."""
    from herdr_kit.adapters.pi_cli_runner import PiCliRunner  # noqa: PLC0415

    root = home or str(Path.home())
    sandbox = BwrapSandbox(lambda: detect_layout(root), writable=writable)
    return SandboxedRunner(PiCliRunner(sandbox, model=model, timeout_s=timeout_s), sandbox)
