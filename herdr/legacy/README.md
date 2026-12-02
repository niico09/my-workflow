# Legacy snapshot: herdr-flow

`herdr_flow.py` is a verbatim copy of the single-file `herdr-flow` tool (Python stdlib,
2071 lines) taken from `~/.local/bin/herdr-flow`, sha256
`33aaedcbe3e8f9aa0c97fa9d9b2dd20787a218457bfe82c8dbd91d3a73f3efb4`. It is the behavioral
reference for the migration into `herdr_kit` until the T1 cutover: the characterization
suite in `tests/characterization/` runs against it, and the migrated entry point must
pass the same suite. Do not edit it; it is excluded from ruff and pyright on purpose.
