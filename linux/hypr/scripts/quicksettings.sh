#!/usr/bin/env bash
# quicksettings.sh — panel de ajustes rapidos (estilo flyout).
# Muestra el estado actual en la barra de busqueda y ejecuta la accion elegida.
set -u

THEME="$HOME/.config/rofi/dark.rasi"
TERMINAL="foot"

# ── estado ────────────────────────────────────────────────────────────────
vol_line=$(wpctl get-volume @DEFAULT_AUDIO_SINK@ 2>/dev/null)
vol=$(grep -oP 'Volume: \K[0-9.]+' <<<"$vol_line")
vol=${vol:-0}
vol_pct=$(awk -v v="$vol" 'BEGIN { printf "%d", v * 100 }')
muted=no
grep -q "MUTED" <<<"$vol_line" && muted=yes

net=$(nmcli -t -f NAME connection show --active 2>/dev/null | head -1)
net=${net:-"sin conexion"}

status="Sonido ${vol_pct}%"
[ "$muted" = "yes" ] && status="$status (silenciado)"
status="$status  ·  Red: $net"

# ── opciones ──────────────────────────────────────────────────────────────
ACT=(
    mute volup voldown
    network lock
    waybar reload
)

NAME=(
    "Silenciar / reactivar el sonido"
    "Subir volumen (+5%)"
    "Bajar volumen (-5%)"
    "Ajustes de red (nmtui)"
    "Bloquear la pantalla"
    "Reiniciar Waybar"
    "Recargar la configuracion de Hyprland"
)

LABELS=()
for i in "${!ACT[@]}"; do
    LABELS+=("[$i]  ${NAME[$i]}")
done

SEL=$(printf '%s\n' "${LABELS[@]}" | rofi -dmenu -i \
        -p "$status" -theme "$THEME" -no-custom -lines 8)
[ -z "$SEL" ] && exit 0

IDX=$(grep -o '^\[[0-9]*\]' <<<"$SEL" | tr -d '[]')
[ -z "$IDX" ] && exit 0

case "${ACT[$IDX]}" in
    mute)    wpctl set-mute @DEFAULT_AUDIO_SINK@ toggle >/dev/null 2>&1 ;;
    volup)   wpctl set-volume -l 1.5 @DEFAULT_AUDIO_SINK@ 5%+ >/dev/null 2>&1 ;;
    voldown) wpctl set-volume @DEFAULT_AUDIO_SINK@ 5%- >/dev/null 2>&1 ;;
    network) setsid "$TERMINAL" -e nmtui >/dev/null 2>&1 & ;;
    lock)    setsid hyprlock >/dev/null 2>&1 & ;;
    waybar)  killall -SIGUSR2 waybar 2>/dev/null ;;
    reload)  hyprctl reload >/dev/null 2>&1 ;;
esac
