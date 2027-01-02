# Drain-patterns con evidencia ejecutable y check de integridad de tests

## 1. `herdr-orq drain-patterns` con criterio de admisión y evidencia ejecutable

Los hallazgos repetidos de `herdr-flow drain` solo pasan a regla/check en código si cumplen el criterio explícito de admisión:

- **Repetición mínima:** `count >= --min` (default `2`) y `rounds/flows >= --min-rounds` (default `1`).
- **Evidencia ejecutable obligatoria:** un check determinístico (`--evidence-cmd` con `--without-fix-dir` y `--with-fix-dir`, o `--evidence-json`) que:
  - **Falla** sobre el código sin el fix (`exit != 0`).
  - **Pasa** sobre el código con el fix (`exit == 0`).
  - Tiene **0 falsos positivos** sobre el baseline (`--baseline-dir` opcional).

Todo intento de `--promote` que no cumple el criterio queda registrado en el registry con `status: "rejected"` y `rejection_reasons`, y aparece listado en `herdr-orq drain-patterns`.

Ejemplo:
```bash
herdr-orq drain-patterns --promote <PATTERN_ID> --target "ruff rule BLE001" \
  --evidence-cmd "ruff check --select BLE001" \
  --without-fix-dir /tmp/before \
  --with-fix-dir /tmp/after \
  --baseline-dir /tmp/baseline \
  --min-rounds 2
```

## 2. Check determinístico contra tests manipulados (`herdr-flow check-tests`)

Compara el diff contra la base (`--base`, default `HEAD`) para JS/TS (jest/vitest) y Python (pytest/unittest) y marca:

- `deleted-test`: archivos de test eliminados o bloques/funciones de test borrados.
- `skipped-or-focused-test`: nuevos `.skip`, `.only`, `.todo`, `xit`, `xdescribe`, `@pytest.mark.skip/xfail`, `@unittest.skip`.
- `weakened-assertion`: reducción neta de aserciones o reemplazos debilitados (`toBe` → `toBeTruthy`, `assert x == y` → `assert x is not None`).
- `mass-snapshot-update`: actualización masiva de snapshots (`*.snap` / `__snapshots__`).
- `coverage-or-config-weakened`: baja de umbrales de coverage o nuevas exclusiones en configs de test/coverage.
- `co-modified-test`: tests existentes modificados en el mismo diff que el archivo de producción que cubren, sin justificación explícita (`test-change-justified:`).

### Cómo habilitarlo en `flow.json`

Opción A — entrada explícita en `pre_review_checks` (default `warn`, o `required` para bloquear):
```json
{
  "name": "test-integrity",
  "cmd": ["herdr-flow", "check-tests", "--severity", "warn"],
  "mode": "warn"
}
```

Opción B — atajo declarativo en el repo entry de `flow.json`:
```json
"test_integrity": "warn"
```
(Cambiá `"warn"` por `"required"` cuando quieras que bloquee el gate.)
