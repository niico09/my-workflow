# Experimento `review-correctness`: variantes A vs B vs C

- **Fecha:** 2027-01-01
- **Decisión:** **Se mantiene la variante A (`~/.agents/skills/review-correctness/SKILL.md`) en producción.** Las variantes **B** y **C** quedan **descartadas** y archivadas en esta carpeta (`variant-b.SKILL.md`, `variant-c.SKILL.md`) como referencia para futuras iteraciones.
- **Commits de referencia en `herdr-kit`:** `9120233` (merge `--live-review` + `--judge-model` desde `feat/review-eval-dataset`), `3349087` (refuerzo de JSON sin markdown fences en `opencode_reviewer.py`, aplicado antes de medir C).

---

## 1. Setup del experimento

- **Dataset holdout:** `evals/local/holdout-all.jsonl` (24 casos, split `holdout`: **11 `bug`/`fail`** y **13 `clean`/`pass`**), minado del pool de repos de desarrollo (`acme-loans-be`: 4 bug / 1 clean; `acme-loans-fe`: 3 bug / 4 clean; `Acme-be`: 4 bug / 6 clean; `landing-web`: 0 bug / 2 clean; `Acme-fe` y `the-eye` no aportaron casos al split `holdout`).
- **Reviewer evaluado:** `opencode-go/deepseek-v4.1-flash` (modelo de producción).
- **Juez separado (`--live-judge opencode`):** `openai/gpt-6-luna` (otra familia distinta a DeepSeek para evitar sesgo de autorevisión; tarifa de referencia $0.10/M input, $0.50/M output).
- **Parámetros:** `--runs 1 --timeout 300 --max-diff-chars 24000`, exportación a LangSmith dataset `herdr-live-review-holdout-ab`.

### Comandos exactos ejecutados

Corrida A vs B:
```bash
herdr-orq eval-skill-ab \
  --dataset evals/local/holdout-all.jsonl \
  --skills-dir ~/.agents/skills \
  --candidate-skills-dir /tmp/ab-candidate-skills \
  --skill review-correctness \
  --split holdout \
  --runs 1 \
  --live-review \
  --live-judge opencode \
  --model opencode-go/deepseek-v4.1-flash \
  --judge-model openai/gpt-6-luna \
  --max-diff-chars 24000 \
  --timeout 300 \
  --langsmith-dataset herdr-live-review-holdout-ab \
  --out evals/runs
```

Corrida de variante C (comparada offline contra los resultados guardados de A y B):
```bash
herdr-orq eval-reviews \
  --dataset evals/local/holdout-all.jsonl \
  --skills-dir /tmp/ab-candidate-c \
  --split holdout \
  --runs 1 \
  --live-review \
  --live-judge opencode \
  --model opencode-go/deepseek-v4.1-flash \
  --judge-model openai/gpt-6-luna \
  --max-diff-chars 24000 \
  --timeout 300 \
  --langsmith-dataset herdr-live-review-holdout-ab \
  --out evals/runs
```

---

## 2. Qué cambió cada variante

- **Variante A (Baseline — producción):** skill actual `review-correctness` (`~/.agents/skills/review-correctness/SKILL.md`), concisa y directa sobre corrección, seguridad, tests, invariantes y severidades (`blocker`/`major`/`minor`).
- **Variante B (`variant-b.SKILL.md` — descartada):** A + sección *"Reglas de precisión y causa raíz"* con dos reglas:
  1. **Bloqueo solo con fallo concreto:** marcar `blocker`/`major` solo con mecanismo exacto de falla en `archivo:línea` dentro del diff (repro concreto, condición de borde, contrato roto o invariante violado).
  2. **Una entrada por causa raíz:** agrupar síntomas repetidos de un mismo bug en un único hallazgo con `archivo:línea` principal y arreglo mínimo verificable.
- **Variante C (`variant-c.SKILL.md` — descartada):** A + solo la regla de **deduplicación por causa raíz** con `archivo:línea` principal, diagnóstico accionable y arreglo mínimo verificable, **sin** la regla de repro y manteniendo explícitamente el **umbral de bloqueo de A** (ante duda razonable de defecto funcional, seguridad o falta de test de lo nuevo, `major`/`blocker` y `fail`).

---

## 3. Resultados comparativos (A vs B vs C)

| Métrica | A (Baseline) | B (Descartada) | C (Descartada) |
|---|---:|---:|---:|
| **Live verdict accuracy (total)** | **21/22 (95.5%)** | 17/21 (81.0%) | 17/22 (77.3%) |
| └─ PRs con bug (`fail`) | **10/11 (90.9%)** *(0 err)* | 7/10 (70.0%) *(1 err)* | 6/9 (66.7%) *(2 err)* |
| └─ PRs limpios (`pass`) | **11/11 (100.0%)** *(2 err)* | 10/11 (90.9%) *(2 err)* | 11/13 (84.6%) *(0 err)* |
| **Root-cause recall (total)** | 5/36 (13.9%) | 3/34 (8.8%) | 4/11 (36.4%)\* |
| └─ Recall excl. `acme-be-pr-253` (23 RCs) | **5/13 (38.5%)** | 3/11 (27.3%) | 4/11 (36.4%) |
| **Root-cause precision** | 5/31 (16.1%) | **3/16 (18.8%)** | 4/23 (17.4%) |
| **FP / PR limpio (`clean_pr_fp_groups`)** | 0.91 (10 en 4/11) | **0.27 (3 en 3/11)** | 0.38 (5 en 4/13) |
| **Diagnosis correct** | 10/14 (71.4%) | **9/10 (90.0%)** | **9/10 (90.0%)** |
| **Suggested fix valid** | 10/14 (71.4%) | 8/10 (80.0%) | **10/10 (100.0%)** |
| **Errores JSON / Timeouts** | 2 / 0 | 3 / 0 | 2 / 0 |
| **Tiempo total (casos válidos)** | 745.5s (media 33.9s) | 879.8s (media 41.9s) | 1069.7s (media 48.6s) |
| **Tokens combinados (reviewer + juez)** | 780,524 in / 11,072 out | 625,246 in / 7,470 out | 817,065 in / 9,202 out |

*\*En C, el caso `acme-be-pr-253` (que acumula 23 root causes) dio error JSON, reduciendo el denominador de 36 a 11; comparando de forma homogénea sin ese outlier, A = 5/13 (38.5%), B = 3/11 (27.3%) y C = 4/11 (36.4%).*

### Test exacto de McNemar en pares comunes válidos

- **B vs A (19 pares comunes válidos, 5 incompletos):**
  - Ambos OK: 16 · Ambos errados: 1 (`acme-be-pr-252`)
  - Improved (A mal → B bien): **0** · Regressed (A bien → B mal): **2** (`acme-be-pr-253`, `acme-loans-be-pr-304`)
  - **McNemar exact two-sided `p = 0.5000`**
- **C vs A (20 pares comunes válidos, 4 incompletos):**
  - Ambos OK: 16 · Ambos errados: 1 (`acme-be-pr-252`)
  - Improved (A mal → C bien): **0** · Regressed (A bien → C mal): **3** (`acme-be-pr-455`, `acme-loans-be-pr-304`, `landing-web-pr-60`)
  - **McNemar exact two-sided `p = 0.2500`**

---

## 4. Motivo del descarte de cada variante

- **Por qué se descartó B:** la regla de *"bloquear solo con fallo concreto / repro"* volvió demasiado permisivo al reviewer. Aunque recortó drásticamente el ruido en PRs limpios (FP/PR limpio de 0.91 a 0.27) y subió la calidad por hallazgo (`diagnosis_correct` 71.4% → 90.0%, `suggested_fix_valid` 71.4% → 80.0%), hizo caer la detección de PRs con bug de **90.9% a 70.0%** (dejó pasar `acme-be-pr-253` y `acme-loans-be-pr-304`) y redujo el recall sin outlier de 38.5% a 27.3%.
- **Por qué se descartó C:** aisló bien el beneficio de la deduplicación (`diagnosis_correct` 90.0%, `suggested_fix_valid` **100.0%**, FP/PR limpio bajó 58% de 0.91 a 0.38 y mantuvo el recall sin outlier en 36.4% vs 38.5%), pero **descalibró el veredicto global de 95.5% a 77.3%**: dejó pasar 2 bugs que A frenaba (`acme-be-pr-455`, `acme-loans-be-pr-304`) y metió 2 falsos `fail` en PRs limpios (`landing-web-pr-60`, `acme-loans-fe-pr-426`), con 0 mejoras vs 3 regresiones en pares comunes frente a A.

---

## 5. Limitaciones del experimento

1. **Tamaño de muestra chico (`n = 24`)** y **una sola corrida por caso (`--runs 1`)**: no permite separar con certeza cuánto de la caída en C se debe a la prosa extra vs varianza intrínseca de `deepseek-v4.1-flash` (McNemar da `p = 0.50` y `p = 0.25`, no significativos con α = 0.05).
2. **~8–10% de respuestas sin JSON válido** (`invalid review JSON after repair retry` en 2/24 en A, 3/24 en B y 2/24 en C: `acme-loans-fe-pr-426`, `acme-loans-fe-pr-460`, `acme-be-pr-430`, `acme-loans-fe-pr-27`, `landing-web-pr-60`, `acme-be-pr-253`), incluso tras el refuerzo de prompt `3349087`.
3. **Outlier `acme-be-pr-253` con 23 root causes:** domina el denominador del recall agregado (23 de 36 root causes totales) y distorsiona la métrica si no se reporta también el recall sin ese caso.

---

## 6. Ideas para refinar en el futuro

1. **Loguear el snippet de respuesta cruda en errores de JSON:** guardar los primeros/últimos ~500 caracteres cuando falla `parse_live_review_json` tras el repair retry, para distinguir si el modelo se queda sin tokens de salida, imprime texto sin JSON o corta a mitad de objeto.
2. **Medir varianza intrínseca de A con `--runs 3`:** antes de iterar más prosa, conocer la estabilidad base de `opencode-go/deepseek-v4.1-flash` en los mismos 24 casos.
3. **Probar otro modelo reviewer** (comparar A contra un modelo más fuerte en localización exacta de causa raíz, dado que el recall sin outlier hoy es ~38.5%).
4. **Mover la deduplicación a post-proceso en código en vez de prosa del skill:** agrupar findings por causa raíz / `archivo:línea` en el harness/gate (o en `herdr-flow drain`) para obtener la reducción de FP/ruido de B y C **sin alterar el prompt ni el umbral de veredicto de A**.
5. **Ampliar el dataset `holdout`** (sumar más PRs limpios y con bug balanceados entre repos, y normalizar/dividir outliers multi-fix como `acme-be-pr-253`).

---

## 7. Links a LangSmith (`herdr-live-review-holdout-ab`)

- **Variante A (Baseline — `herdr-live-review-holdout-ab-baseline-82cb5c74`):**
  https://aws.smith.langchain.com/o/35bf9b19-6eda-4411-b3d6-b261206de254/datasets/0823e3e4-830c-4b27-a7b4-577f08a063c8/compare?selectedSessions=2b22adbd-858b-4566-acfb-41010fd5d0eb
- **Variante B (Descartada — `herdr-live-review-holdout-ab-candidate-95bc0b3a`):**
  https://aws.smith.langchain.com/o/35bf9b19-6eda-4411-b3d6-b261206de254/datasets/0823e3e4-830c-4b27-a7b4-577f08a063c8/compare?selectedSessions=7cafe88d-1cfd-4a83-9f60-4750132f257f
- **Variante C (Descartada — `herdr-live-review-holdout-ab-eval-91d899b5`):**
  https://aws.smith.langchain.com/o/35bf9b19-6eda-4411-b3d6-b261206de254/datasets/0823e3e4-830c-4b27-a7b4-577f08a063c8/compare?selectedSessions=175e4f55-df84-4118-9fd7-c096a0d7ec31
