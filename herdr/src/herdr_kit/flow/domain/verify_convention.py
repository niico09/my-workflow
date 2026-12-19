"""Runtime verification convention: a repo's verify command, its artifacts and summary.

A repo entry in ``flow.json`` may declare ``verify``: the command that exercises the
project at runtime (UI flows through a browser or real API calls), the feature map that
describes those flows, and where local evidence (screenshots, videos, logs) is written.
The command runs through the deterministic pre-review pipeline, artifacts stay outside
git, and the delivery prompt carries a redacted ``Verification`` section.

This module is pure: parsing, adapting the config to a pre-review check, and rendering
the Markdown section. Running commands, reading artifacts and persisting the summary are
CLI/application concerns.
"""

from __future__ import annotations

import math
import shlex
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Literal, cast

from herdr_kit.flow.domain.checks_gate import PreReviewCheck
from herdr_kit.flow.domain.errors import ConfigError

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

type VerifyMode = Literal["required", "warn"]

DEFAULT_FEATURE_MAP = "feature-map.md"
DEFAULT_ARTIFACTS_DIR = ".herdr/verify"
DEFAULT_VERIFY_TIMEOUT_S = 300.0


@dataclass(frozen=True, slots=True)
class VerifyConfig:
    """The validated ``verify`` object of one repo entry."""

    cmd: tuple[str, ...]
    feature_map: str = DEFAULT_FEATURE_MAP
    artifacts_dir: str = DEFAULT_ARTIFACTS_DIR
    timeout_s: float = DEFAULT_VERIFY_TIMEOUT_S
    mode: VerifyMode = "required"


@dataclass(frozen=True, slots=True)
class VerificationSummary:
    """What a verification run reports in the flow state and the delivery prompt."""

    diff_hash: str
    checks: tuple[tuple[str, str], ...]
    artifacts: tuple[str, ...]
    feature_map: str | None = None


def parse_verify_config(entry: Mapping[str, object]) -> VerifyConfig | None:
    """Read the optional ``verify`` object from one repo entry.

    Returns ``None`` when the key is absent, so existing configs behave exactly as before.

    Raises:
        ConfigError: the value is not an object, or a field has an invalid shape.
    """
    if "verify" not in entry:
        return None
    raw = entry.get("verify")
    if not isinstance(raw, dict):
        raise ConfigError("'verify' must be an object")
    verify = cast("Mapping[str, object]", raw)
    return VerifyConfig(
        cmd=_parse_command(verify.get("cmd")),
        feature_map=_parse_relative_path(verify, "feature_map", DEFAULT_FEATURE_MAP),
        artifacts_dir=_parse_relative_path(verify, "artifacts_dir", DEFAULT_ARTIFACTS_DIR),
        timeout_s=_parse_timeout(verify),
        mode=_parse_mode(verify),
    )


def verify_as_precheck(config: VerifyConfig) -> PreReviewCheck:
    """Adapt a verify config into the Step 1 pre-review check pipeline."""
    return PreReviewCheck(
        name="verify",
        cmd=config.cmd,
        timeout_s=config.timeout_s,
        mode=config.mode,
        kind="generic",
    )


def format_verification_section(
    summary: VerificationSummary, *, redact_fn: Callable[[str], str] | None = None
) -> str:
    """Render a clean Markdown ``Verification`` section for the delivery prompt.

    Every check name/result, the feature-map path and every local artifact path goes
    through ``redact_fn`` when provided, so no secret reaches the prompt or the PR body.
    """

    def clean(value: str) -> str:
        return redact_fn(value) if redact_fn is not None else value

    lines = ["## Verification", "", "### Checks"]
    if summary.checks:
        for name, result in summary.checks:
            lines.append(f"- {clean(name)}: {clean(result)}")
    else:
        lines.append("- (none)")
    if summary.feature_map is not None:
        lines.extend(["", f"Feature map: `{clean(summary.feature_map)}`"])
    lines.extend(["", "### Artifacts (local, kept outside git)"])
    if summary.artifacts:
        lines.extend(f"- `{clean(artifact)}`" for artifact in summary.artifacts)
    else:
        lines.append("- (none)")
    return "\n".join(lines).rstrip() + "\n"


def _parse_command(raw: object) -> tuple[str, ...]:
    if isinstance(raw, str):
        try:
            parts = shlex.split(raw)
        except ValueError as exc:
            raise ConfigError(f"verify: 'cmd' has invalid shell quoting: {exc}") from exc
    elif isinstance(raw, list):
        values = cast("list[object]", raw)
        if not all(isinstance(value, str) for value in values):
            raise ConfigError("verify: 'cmd' list must contain only strings")
        parts = [cast("str", value) for value in values]
    else:
        raise ConfigError("verify: 'cmd' must be a string or a list of strings")
    if not parts or any(not part for part in parts):
        raise ConfigError("verify: 'cmd' must be a non-empty command")
    return tuple(parts)


def _parse_relative_path(verify: Mapping[str, object], key: str, default: str) -> str:
    if key not in verify:
        return default
    raw = verify[key]
    if not isinstance(raw, str) or not raw.strip():
        raise ConfigError(f"verify: '{key}' must be a non-empty relative path")
    path = PurePosixPath(raw.strip())
    if not path.parts or path.is_absolute() or ".." in path.parts:
        raise ConfigError(f"verify: '{key}' must be a non-empty relative path")
    return str(path)


def _parse_timeout(verify: Mapping[str, object]) -> float:
    if "timeout_s" not in verify:
        return DEFAULT_VERIFY_TIMEOUT_S
    raw = verify["timeout_s"]
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ConfigError("verify: 'timeout_s' must be a positive number")
    value = float(raw)
    if not math.isfinite(value) or value <= 0:
        raise ConfigError("verify: 'timeout_s' must be a positive number")
    return value


def _parse_mode(verify: Mapping[str, object]) -> VerifyMode:
    raw = verify.get("mode", "required")
    if raw == "required":
        return "required"
    if raw == "warn":
        return "warn"
    raise ConfigError("verify: 'mode' must be 'required' or 'warn'")
