"""Console entry point for ``herdr-flow``.

The command still runs the legacy module while the strangler-fig migration extracts
its pieces into strict, typed modules; this file is the stable composition root that
the installed console script points at.
"""

from __future__ import annotations

import sys

from herdr_kit.cli._legacy_flow import main as _legacy_main


def main(argv: list[str] | None = None) -> int:
    """Run herdr-flow with ``argv`` (default: ``sys.argv[1:]``) and return its exit code."""
    return _legacy_main(argv)


if __name__ == "__main__":
    sys.exit(main())
