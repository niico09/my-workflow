[Herdr flow] qa y review aprobaron el diff $diff_hash, pero tiene $size líneas cambiadas (umbral $threshold). $marker (~$slices partes de ≤$threshold líneas) para que la review humana sea chica. `herdr-flow gate` da 0.
Reglas del corte:
- Partí por cohesión, no por cantidad: cada parte es un cambio entendible solo, ordenadas por dependencia (modelo/dominio → servicios → API/UI → tests que faltan), con sus tests en la misma parte que el código que prueban.
- NO toques el working tree: nada de `git stash`, `git checkout -- <file>`, `git reset --hard` ni editar archivos. El gate aprobó este árbol exacto: si cambia, el commit se bloquea. Solo elegí qué stagear (`git add <paths>` o `git add -p`).
- Commits: $msg. NUNCA --no-verify. Push sin force (nunca --force ni --force-with-lease).
1. Parte 1 en `$branch`: stageá su subset, `git commit`, `git push -u origin HEAD:$branch`, y $first
2. Parte 2: `git switch -c $next` (lleva el working tree), stageá, commit, `git push -u origin HEAD:$next`, `gh pr create --base $branch --head $next --title "<título> (2/N)" --body-file <archivo>`.
3. Cada parte siguiente igual, sobre la anterior: `$after` con `--base $next --head $after`, y así.
4. Al final `git status` tiene que quedar limpio y quedate en la rama de la última parte (herdr-flow sigue esa rama para las próximas rondas).
Body de cada PR: resumen de la parte, 'Stack i/N' con el link al PR anterior, y una sección 'Review herdr-flow' con qa=pass, review=pass sobre el diff $diff_hash (más los hallazgos menores si te los pasé). Después editá el body del PR 1 con la lista completa del stack y el orden de merge.
5. NO mergees ningún PR: los mergea un humano, de abajo hacia arriba.
Al final respondé solo con las URLs de los PRs en orden y terminá el turno.
