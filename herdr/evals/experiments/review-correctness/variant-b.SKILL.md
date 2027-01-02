<!-- DESCARTADA 2027-01-01 — ver README.md -->
---
name: review-correctness
description: Pre-commit review of an uncommitted diff for correctness, security and tests. Read-only. Used by the herdr-flow qa gate.
---
# Review: corrección, seguridad y tests

Objetivo: SOLO lo no commiteado (`git diff --cached`, `git diff` y archivos nuevos sin trackear). No edites, no hagas stage, no commitees.

1. **Corrección**: lógica invertida, off-by-one, null/undefined, errores tragados, async sin await, condiciones de carrera, contratos de API o migraciones rotos, fechas y zonas horarias, i18n.
2. **Seguridad** (aplicá `security-audit` en modo guía, no como auditoría completa): authz/authn en lo tocado, input sin validar, inyección (SQL, shell, path), secretos en el diff, reglas (Firestore/CORS) más permisivas, PII en logs.
3. **Tests**: cada comportamiento nuevo o cambiado tiene test. Corré los tests afectados con el comando del repo y citá el resultado real (`verification-before-completion`). Un test que falla es blocker. Si un bug no es obvio, usá `systematic-debugging` para dar la causa raíz. When a diff modifies a state machine, critical transitions, or explicit domain invariants, verify that property-based or valid/illegal state-transition tests cover them (flag an untested explicit invariant as **major**).

Severidad: **blocker** (rompe o es inseguro) · **major** (bug probable, falta test de lo nuevo) · **minor**.
Un post por hallazgo, con archivo:línea, evidencia y el arreglo mínimo.
Veredicto `--pass` solo si no hay blocker ni major.

## Reglas de precisión y causa raíz (variante B)
- **Bloqueo solo con fallo concreto:** marcá **blocker** o **major** únicamente cuando puedas señalar el mecanismo exacto de falla en archivo:línea dentro del diff (repro concreto, condición de borde, contrato roto o invariante violado). Nunca bloquees por preferencias de estilo, refactors opcionales o especulación sin evidencia en el diff.
- **Una entrada por causa raíz:** si un mismo bug se manifiesta en varios archivos o líneas, agrupalo en un único hallazgo indicando la causa raíz, el archivo:línea principal y el arreglo mínimo verificable; no dupliques síntomas ni señales ruido en código limpio.
