"""E2E naming: one test file and one output folder per run."""

from __future__ import annotations

from herdr_kit.orchestration.domain.run import RunId
from herdr_kit.verification.domain.e2e import e2e_test_path, output_dir, run_slug

RUN = RunId("20261127-021509-agregar-favoritos")


def test_the_run_slug_names_the_test_and_its_output() -> None:
    assert run_slug(RUN) == "agregar-favoritos"
    assert e2e_test_path(RUN) == "tests/agregar-favoritos.e2e.ts"
    assert output_dir(RUN) == ".e2e/herdr-agregar-favoritos"
