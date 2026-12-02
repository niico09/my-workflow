"""Env values and their redaction: nothing an env file holds survives into a log."""

from __future__ import annotations

import json

from hypothesis import given
from hypothesis import strategies as st

from herdr_kit.verification.domain.secrets import MASK, env_values, redact

ENV = """\
# database
export DB_URL="postgres://app:s3cr3t@db:5432/app"
API_KEY='abcd-1234'
TOKEN=plainvalue # trailing comment
EMPTY=
SHORT=abc
PORT=4000
   SPACED =  spaced-value
not a pair
"""


def test_env_values_skips_comments_blanks_short_and_public_values() -> None:
    assert env_values(ENV) == frozenset(
        {
            "postgres://app:s3cr3t@db:5432/app",
            "abcd-1234",
            "plainvalue",
            "spaced-value",
        }
    )


def test_quoted_values_keep_their_hash() -> None:
    assert env_values('PASS="a#b c"\n') == frozenset({"a#b c"})


def test_redact_replaces_every_occurrence_longest_first() -> None:
    secrets = frozenset({"abcd", "abcd-1234"})

    assert redact("key=abcd-1234 and abcd again", secrets) == f"key={MASK} and {MASK} again"


def test_redact_without_secrets_is_the_identity() -> None:
    assert redact("nothing here", frozenset()) == "nothing here"


SECRET = st.text(alphabet="ab*-=x", min_size=4, max_size=8)


@given(st.text(alphabet="ab*-=x \n", max_size=60), st.frozensets(SECRET, max_size=4))
def test_no_secret_survives_redaction(text: str, secrets: frozenset[str]) -> None:
    redacted = redact(text, secrets)

    assert not any(secret in redacted for secret in secrets)


@given(st.text(alphabet="ab*-=x \n", max_size=60), st.frozensets(SECRET, max_size=4))
def test_redaction_is_idempotent(text: str, secrets: frozenset[str]) -> None:
    once = redact(text, secrets)

    assert redact(once, secrets) == once


@given(st.lists(SECRET, min_size=1, max_size=3), st.text(alphabet="ab \n", max_size=20))
def test_a_secret_embedded_in_a_log_never_survives(secrets: list[str], noise: str) -> None:
    log = noise.join(secrets) + noise

    redacted = redact(log, frozenset(secrets))

    assert not any(secret in redacted for secret in secrets)


def test_public_literals_of_plain_keys_are_not_secrets() -> None:
    env = (
        "DEBUG=true\nCI=False\nUSE_TLS=off\nFEATURE=none\nNODE_ENV=development\n"
        "HOST=localhost\nBIND=127.0.0.1\nPORT=4000\nTIMEOUT_MS=30000\nRATIO=0.25\n"
    )

    assert env_values(env) == frozenset()


def test_secret_like_keys_are_redacted_whatever_their_value() -> None:
    env = "DB_PASSWORD=true\nAPI_TOKEN=12345678\nAUTH_API_KEY=localhost\nPGPASSWORD=5432\n"

    assert env_values(env) == frozenset({"true", "12345678", "localhost", "5432"})


def test_non_literal_values_of_plain_keys_stay_secrets() -> None:
    env = "DB_HOST=db.internal.example\nBASE_URL=http://localhost:5001\n"

    assert env_values(env) == frozenset({"db.internal.example", "http://localhost:5001"})


def test_redacted_json_evidence_stays_parseable() -> None:
    env = "CI=false\nHOST=localhost\nPORT=40849\nAPI_KEY=abcd-1234\n"
    report = json.dumps(
        {"ci": False, "port": 40849, "origin": "http://localhost:40849", "k": "abcd-1234"}
    )

    parsed = json.loads(redact(report, env_values(env)))

    assert parsed == {"ci": False, "port": 40849, "origin": "http://localhost:40849", "k": MASK}


def test_numeric_credentials_stay_secrets() -> None:
    env = (
        "ADMIN_PIN=8812\nOTP_SEED=99887766\nVERIFICATION_CODE=917364\nCVV=1234\n"
        "ACCOUNT_NUMBER=4111111111111111\nMEMBER_NO=123456\n"
    )

    assert env_values(env) == frozenset(
        {"8812", "99887766", "917364", "1234", "4111111111111111", "123456"}
    )


def test_flags_named_like_signup_or_session_stay_public() -> None:
    assert env_values("SIGNUP_ENABLED=false\nSESSION_TIMEOUT=3600\n") == frozenset()
