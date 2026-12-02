#!/usr/bin/env bash
# ┏━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┓
# ┃  force-split.sh — forzar el mosaico del workspace activo             ┃
# ┗━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┛
#
# Contexto: windowrules.conf maximiza TODA ventana tiling al abrir
# (`windowrule2 = maximize, floating:0`). El maximizado es un estado POR
# VENTANA que tapa el mosaico dwindle: dos ventanas ya están "split" por
# debajo, sólo hay que sacarles el maximizado. Este script lo hace con
# TODAS las ventanas del workspace activo de un saque.
#
# Uso:      force-split.sh            → restaura minimizadas y des-maximiza el workspace activo
# Atajo:    Super+Shift+J             (user-config.lua)
#
# Qué toca: ventanas tiling, visibles, del workspace ACTIVO, con
# fullscreen != 0 (1 maximizado / 2 fullscreen). No toca flotantes.
# Si el foco está en special:minimized, primero restaura esas ventanas para
# evitar que el atajo quede “atrapado” en la pila de minimizadas.
#
# Primitivas (0.56.2, config Lua): hl.dsp.focus({window="address:X"}) +
# hl.dsp.window.fullscreen_state({action="set", internal=0, client=0}).
set -u

MINIMIZE_SCRIPT="$HOME/.config/hypr/scripts/minimize-window.sh"
SPECIAL_MINIMIZED="special:minimized"

# ── si hay ventanas minimizadas, restaurarlas primero ─────────────────────
MINIMIZED_COUNT=$(hyprctl -j clients 2>/dev/null | jq -r --arg s "$SPECIAL_MINIMIZED" '
    [ .[] | select(.mapped and (.hidden | not)) | select(.workspace.name == $s) ] | length
' 2>/dev/null || printf '0')

if (( MINIMIZED_COUNT > 0 )) && [[ -x "$MINIMIZE_SCRIPT" ]]; then
    "$MINIMIZE_SCRIPT" restore >/dev/null 2>&1 || true
fi

# ── workspace activo (si sigue siendo un special, enfocar un workspace normal) ──
WS=$(hyprctl -j activeworkspace 2>/dev/null | jq -r '.name // empty')
[ -z "$WS" ] && exit 0
case "$WS" in
special:*)
    NEXT_WS=$(hyprctl -j workspaces 2>/dev/null | jq -r '[.[] | select(.id > 0)] | sort_by(.id) | .[0].name // "1"')
    hyprctl dispatch "hl.dsp.focus({ workspace = \"$NEXT_WS\" })" >/dev/null 2>&1 || true
    WS=$(hyprctl -j activeworkspace 2>/dev/null | jq -r '.name // empty')
    case "$WS" in special:* | "") exit 0 ;; esac
    ;;
esac

ORIG=$(hyprctl -j activewindow 2>/dev/null | jq -r '.address // empty')

# ── ventanas a des-maximizar ──────────────────────────────────────────────
mapfile -t ADDRS < <(hyprctl -j clients 2>/dev/null | jq -r --arg ws "$WS" '
    [ .[] | select(.workspace.name == $ws)
          | select(.mapped and (.hidden | not))
          | select(.floating | not)
          | select(.fullscreen != 0)
    ] | .[].address')

(( ${#ADDRS[@]} == 0 )) && exit 0

for addr in "${ADDRS[@]}"; do
    hyprctl dispatch "hl.dsp.focus({ window = \"address:$addr\" })" >/dev/null 2>&1
    hyprctl dispatch "hl.dsp.window.fullscreen_state({ action = \"set\", internal = 0, client = 0 })" >/dev/null 2>&1
done

# ── devolver el foco a la ventana que estaba activa ───────────────────────
[ -n "$ORIG" ] && hyprctl dispatch "hl.dsp.focus({ window = \"address:$ORIG\" })" >/dev/null 2>&1

exit 0
