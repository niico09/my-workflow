"""Secret values of the env files a verification installs, and their redaction.

Every value an installed env file holds (at least :data:`MIN_SECRET_LEN` characters, so
``PORT=1`` does not blank every ``1``) is treated as a secret: it is replaced by
:data:`MASK` in whatever leaves the run (agent prompts, evidence logs, the report).

One exception keeps evidence readable: a public literal (a boolean, a null word, an
environment name, a loopback host, a number) under a key that does not name a secret.
Masking ``CI=false`` blanked every ``false`` of a JSON report and left it unparseable.
A key that names a secret (``*PASSWORD*``, ``*TOKEN*``, ``*KEY*``...) is redacted
whatever its value.
"""

from __future__ import annotations

import re

MASK = "***"
MIN_SECRET_LEN = 4
_QUOTES = ("'", '"')

SECRET_KEY_HINTS: tuple[str, ...] = (
    "PASS", "PWD", "SECRET", "TOKEN", "KEY", "AUTH", "CREDENTIAL", "PRIVATE", "SALT",
    "SIGNING", "SIGNATURE", "CERT", "COOKIE", "DSN",
    "PIN", "OTP", "SEED", "CVV", "CODE", "ACCOUNT",
)  # fmt: skip
"""Substrings of an upper-cased key that make its value a secret, whatever it looks like
(the last row names numeric credentials, which would otherwise pass as numbers)."""

PUBLIC_LITERALS = frozenset(
    {
        "true", "false", "yes", "no", "on", "off", "null", "none", "undefined",
        "development", "production", "staging", "test", "local",
        "localhost", "127.0.0.1", "0.0.0.0", "::1",  # noqa: S104 (a value to keep, not a bind)
    }
)  # fmt: skip
"""Values (lower-cased) that disclose nothing when the key does not name a secret."""

_NUMBER = re.compile(r"-?\d{1,5}(\.\d+)?")
"""A public number: at most five integer digits (ports, counts, timeouts); longer runs of
digits (account numbers, long PINs) stay secret."""


def env_values(text: str) -> frozenset[str]:
    """The secret values of a dotenv text: ``KEY=VALUE`` lines, ``export`` and
    surrounding quotes stripped, comments and blank lines skipped, an unquoted value cut
    at `` #``; public literals of keys that do not name a secret are left out."""
    values: set[str] = set()
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.removeprefix("export ").lstrip().split("=", 1)
        value = _unquote(value.strip())
        if len(value) >= MIN_SECRET_LEN and is_secret_value(key.strip(), value):
            values.add(value)
    return frozenset(values)


def is_secret_value(key: str, value: str) -> bool:
    """Whether ``value`` must be masked: always under a key that names a secret,
    otherwise unless it is a public literal."""
    if any(hint in key.upper() for hint in SECRET_KEY_HINTS):
        return True
    return value.lower() not in PUBLIC_LITERALS and _NUMBER.fullmatch(value) is None


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] in _QUOTES and value[-1] == value[0]:  # noqa: PLR2004
        return value[1:-1]
    if value[:1] in _QUOTES:
        closing = value.find(value[0], 1)
        return value[1:closing] if closing > 0 else value[1:]
    comment = value.find(" #")
    return value[:comment].rstrip() if comment >= 0 else value


def redact(text: str, secrets: frozenset[str]) -> str:
    """``text`` with every occurrence of every secret replaced by :data:`MASK`.

    Longest secrets go first, and passes repeat until none is left: a mask next to other
    characters can never rebuild a secret. Values shorter than :data:`MIN_SECRET_LEN`
    are ignored (as :func:`env_values` does), so every replacement shortens the text and
    the passes end.
    """
    ordered = sorted((s for s in secrets if len(s) >= MIN_SECRET_LEN), key=lambda s: (-len(s), s))
    while True:
        found = [s for s in ordered if s in text]
        if not found:
            return text
        for secret in found:
            text = text.replace(secret, MASK)
