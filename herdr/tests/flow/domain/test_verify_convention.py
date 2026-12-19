"""Opt-in runtime verification convention: config parsing and summary rendering."""

from __future__ import annotations

from typing import Any

import pytest

from herdr_kit.flow.domain.checks_gate import PreReviewCheck
from herdr_kit.flow.domain.errors import ConfigError
from herdr_kit.flow.domain.verify_convention import (
    VerificationSummary,
    VerifyConfig,
    format_verification_section,
    parse_verify_config,
    verify_as_precheck,
)
from herdr_kit.verification.domain.secrets import env_values, redact


def test_absent_verify_key_returns_none() -> None:
    assert parse_verify_config({"worker": "demo-dev"}) is None


def test_parses_defaults() -> None:
    config = parse_verify_config({"verify": {"cmd": ["demo-verify", "--json"]}})

    assert config is not None
    assert config == VerifyConfig(cmd=("demo-verify", "--json"))
    assert config.feature_map == "feature-map.md"
    assert config.artifacts_dir == ".herdr/verify"
    assert config.timeout_s == 300.0
    assert config.mode == "required"


def test_parses_overrides_and_string_command() -> None:
    config = parse_verify_config(
        {
            "verify": {
                "cmd": "demo-verify --flow 'api smoke'",
                "feature_map": "docs/feature-map.md",
                "artifacts_dir": "out/verify",
                "timeout_s": 42,
                "mode": "warn",
            }
        }
    )

    assert config == VerifyConfig(
        cmd=("demo-verify", "--flow", "api smoke"),
        feature_map="docs/feature-map.md",
        artifacts_dir="out/verify",
        timeout_s=42.0,
        mode="warn",
    )


INVALID_ENTRIES: list[dict[str, Any]] = [
    {"verify": None},
    {"verify": "demo-verify"},
    {"verify": {}},
    {"verify": {"cmd": None}},
    {"verify": {"cmd": []}},
    {"verify": {"cmd": ["demo-verify", 1]}},
    {"verify": {"cmd": "   "}},
    {"verify": {"cmd": "demo-verify 'unclosed"}},
    {"verify": {"cmd": "true", "timeout_s": 0}},
    {"verify": {"cmd": "true", "timeout_s": -1}},
    {"verify": {"cmd": "true", "timeout_s": True}},
    {"verify": {"cmd": "true", "timeout_s": "5"}},
    {"verify": {"cmd": "true", "timeout_s": float("nan")}},
    {"verify": {"cmd": "true", "timeout_s": float("inf")}},
    {"verify": {"cmd": "true", "mode": "quiet"}},
    {"verify": {"cmd": "true", "feature_map": ""}},
    {"verify": {"cmd": "true", "feature_map": "  "}},
    {"verify": {"cmd": "true", "feature_map": 5}},
    {"verify": {"cmd": "true", "feature_map": "/abs/feature-map.md"}},
    {"verify": {"cmd": "true", "feature_map": "../feature-map.md"}},
    {"verify": {"cmd": "true", "artifacts_dir": ""}},
    {"verify": {"cmd": "true", "artifacts_dir": "  "}},
    {"verify": {"cmd": "true", "artifacts_dir": 5}},
    {"verify": {"cmd": "true", "artifacts_dir": "/abs/verify"}},
    {"verify": {"cmd": "true", "artifacts_dir": "../verify"}},
]


@pytest.mark.parametrize("entry", INVALID_ENTRIES)
def test_invalid_entries_raise_config_error(entry: dict[str, Any]) -> None:
    with pytest.raises(ConfigError):
        parse_verify_config(entry)


def test_verify_as_precheck_uses_verify_name_and_generic_kind() -> None:
    config = VerifyConfig(cmd=("demo-verify",), timeout_s=12.5, mode="warn")

    check = verify_as_precheck(config)

    assert check == PreReviewCheck(
        name="verify",
        cmd=("demo-verify",),
        timeout_s=12.5,
        mode="warn",
        kind="generic",
    )


def test_format_verification_section_lists_checks_feature_map_and_artifacts() -> None:
    summary = VerificationSummary(
        diff_hash="0123456789abcdef",
        checks=(("verify", "ok"), ("qa", "pass")),
        artifacts=(".herdr/verify/smoke/screenshot.png", ".herdr/verify/smoke/log.txt"),
        feature_map="feature-map.md",
    )

    text = format_verification_section(summary)

    assert text.startswith("## Verification\n")
    assert "- verify: ok" in text
    assert "- qa: pass" in text
    assert "Feature map: `feature-map.md`" in text
    assert "outside git" in text
    assert "- `.herdr/verify/smoke/screenshot.png`" in text
    assert "- `.herdr/verify/smoke/log.txt`" in text


def test_format_verification_section_omits_absent_feature_map_and_handles_no_artifacts() -> None:
    summary = VerificationSummary(
        diff_hash="0123456789abcdef",
        checks=(("verify", "fail (exit code 1)"),),
        artifacts=(),
    )

    text = format_verification_section(summary)

    assert "Feature map" not in text
    assert "- verify: fail (exit code 1)" in text
    assert "(none)" in text


def test_format_verification_section_redacts_every_string_with_the_callback() -> None:
    env = "API_TOKEN=super-secret-token\nDATABASE_PASSWORD=hunter22\n"
    secrets = env_values(env)
    summary = VerificationSummary(
        diff_hash="0123456789abcdef",
        checks=(("verify", "ok; token super-secret-token"),),
        artifacts=(".herdr/verify/hunter22/screenshot.png",),
        feature_map="feature-map-super-secret-token.md",
    )

    text = format_verification_section(
        summary,
        redact_fn=lambda value: redact(value, secrets),
    )

    assert "super-secret-token" not in text
    assert "hunter22" not in text
    assert "***" in text
    assert "- verify: ok; token ***" in text
    assert "- `.herdr/verify/***/screenshot.png`" in text
    assert "Feature map: `feature-map-***.md`" in text
