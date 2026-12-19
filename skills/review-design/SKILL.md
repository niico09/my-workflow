---
name: review-design
description: Pre-commit review of an uncommitted diff for design and simplicity (SOLID, DRY, KISS, YAGNI, readability, blast radius). Read-only. Used by the herdr-flow review gate.
---
# Review: diseño y simplicidad

Objetivo: SOLO lo no commiteado (staged + unstaged + archivos nuevos). No edites nada.

- **SOLID**: responsabilidades mezcladas, módulos que dependen de detalles concretos, interfaces gordas, herencia en vez de composición sin motivo.
- **DRY**: lógica duplicada que ya existe en el repo. Buscala con `rg` o ast-grep antes de afirmarlo.
- **KISS / YAGNI**: abstracciones, flags, parámetros o capas sin un segundo uso real; código muerto o especulativo.
- **Legibilidad**: nombres, funciones largas, anidamiento profundo, comentarios que repiten el código.
- **Blast radius**: por cada símbolo exportado que cambió, listá sus llamadores (LSP/`rg`) y marcá los que se rompen o cambian de comportamiento sin test.
- **Consistencia** con las convenciones del repo; no impongas gustos personales.

Solo hallazgos accionables, con archivo:línea y el cambio más chico que los resuelve.
Severidad: **major** (complejidad o acoplamiento que va a costar) · **minor** (estilo o legibilidad).
Veredicto `--pass` si no hay major.

**Repeated findings**: when a finding repeats across rounds or PRs (including redundant comments or slop-prone patterns), propose promoting it into a deterministic lint rule, type check, or regression test instead of growing AGENTS.md or skills.
