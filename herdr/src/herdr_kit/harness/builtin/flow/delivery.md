[Herdr flow] $repo: qa y review aprobaron el diff $diff_hash. `herdr-flow gate $repo` da 0. Hacé la entrega en este turno:
1. Commit con todo el diff (`git add -A && git commit`): $msg. NUNCA uses --no-verify: si un hook falla, corregí el mensaje y reintentá.
2. Push sin force: `git push -u origin HEAD:$branch` (nunca --force ni --force-with-lease).
3. $pr_step
4. NO mergees el PR: lo mergea un humano.
Al final respondé solo con la URL del PR y terminá el turno.
