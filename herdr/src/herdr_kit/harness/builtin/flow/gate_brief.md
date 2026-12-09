[Herdr flow] repo=$repo rol=$role ronda=$round diff=$tag
Foco: $focus. Es una review PRE-COMMIT y de solo lectura.

${skills_block}Objetivo exacto (cwd $where): lo que el developer todavía NO commiteó:
    git -C $where diff --cached     # staged
    git -C $where diff              # unstaged
    git -C $where ls-files --others --exclude-standard   # archivos nuevos (leelos)
Revisá SOLO ese diff y su blast radius (llamadores, tests y contratos afectados).
No edites ni borres archivos, no hagas stage, no commitees, no corras formatters que escriban.
Nada de comandos destructivos (rm, git clean/restore/checkout/stash): te bloquean y
frenan el flow. Si corrés tests en Python, usá PYTHONDONTWRITEBYTECODE=1.

Un hallazgo accionable por post, con archivo:línea, severidad (blocker|major|minor) y arreglo:
    printf '%s\n' "descripción del hallazgo" | herdr-flow post $repo $role --diff $tag

Al final, SIEMPRE, publicá tu veredicto (aunque no haya hallazgos):
    herdr-flow verdict $repo $role $tag --pass   # sin blocker ni major
    herdr-flow verdict $repo $role $tag --fail

Reglas: no le escribas al worker, no uses herdr agent prompt, no abras diálogo con
otros agentes. Cuando hayas publicado todo, terminá el turno.
