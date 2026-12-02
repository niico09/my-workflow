#!/usr/bin/env bash
# snaplayouts.sh — "Snap layouts" (Win+Z): menu de disposiciones predefinidas.
# Cada opcion delega en snap.sh, que calcula la geometria respetando la barra
# de Waybar, los gaps y el monitor activo.
set -u

SCRIPTS="$HOME/.config/hypr/scripts"
THEME="$HOME/.config/rofi/dark.rasi"

ACT=(
    l r top bottom
    t1 t2 t3
    q1 q2 q3 q4
    max
)

NAME=(
    "Mitad izquierda"
    "Mitad derecha"
    "Mitad superior"
    "Mitad inferior"
    "Tercio izquierdo"
    "Tercio central"
    "Tercio derecho"
    "Cuadrante superior izquierdo"
    "Cuadrante superior derecho"
    "Cuadrante inferior izquierdo"
    "Cuadrante inferior derecho"
    "Maximizar"
)

LABELS=()
for i in "${!ACT[@]}"; do
    LABELS+=("[$i]  ${NAME[$i]}")
done

SEL=$(printf '%s\n' "${LABELS[@]}" | rofi -dmenu -i \
        -p "Distribuir ventana" -theme "$THEME" -no-custom -lines 12)
[ -z "$SEL" ] && exit 0

IDX=$(grep -o '^\[[0-9]*\]' <<<"$SEL" | tr -d '[]')
[ -z "$IDX" ] && exit 0

exec "$SCRIPTS/snap.sh" "${ACT[$IDX]}"
