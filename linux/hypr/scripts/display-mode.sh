#!/usr/bin/env bash
# display-mode.sh — consolida todo en un monitor y libera el otro (estilo Win+P).
#
#   both | ambas      ambas pantallas (layout de config/monitor.lua)
#   dp   | principal  solo DP-1; la vertical queda libre
#   hdmi | vertical   solo el conector vertical; la principal queda libre
#   cycle (default)   alterna both → dp → hdmi → both
#   status            imprime el estado actual sin tocar nada
#
# Bind: Super+P (config/user-config.lua)
#
# Al apagar un monitor, Hyprland mueve TODAS sus ventanas y workspaces al que
# queda (wiki, Monitors: "Disabling a monitor will literally remove it from
# the layout, moving all windows and workspaces to any remaining ones").
# Orden seguro: primero se prende/posiciona el destino, después se apaga el
# otro; nunca se apaga el último monitor real.
set -u

# Override the connectors for your machine if they differ.
MAIN="${DISPLAY_MODE_MAIN:-DP-1}"    # primary / horizontal
VERT="${DISPLAY_MODE_VERT:-HDMI-A-2}"  # vertical

command -v hyprctl >/dev/null || exit 1

# ── API Lua en runtime (Hyprland 0.55+) ──────────────────────────────────
lua() { hyprctl eval "$1" >/dev/null 2>&1; }
dsp() { hyprctl dispatch "$1" >/dev/null 2>&1; }
notify() { notify-send "Pantallas" "$1" 2>/dev/null || true; }

# Espejos de config/monitor.lua. `disabled = false` es obligatorio para
# revivir un monitor apagado en runtime: sin ese campo la regla no lo
# reactiva (verificado en Hyprland 0.56.2).
main_spec() { lua "hl.monitor({ output = \"$MAIN\", mode = \"preferred\", position = \"$1\", scale = 1, disabled = false })"; }
vert_spec() { lua "hl.monitor({ output = \"$VERT\", mode = \"preferred\", position = \"0x0\", scale = 1, transform = 3, disabled = false })"; }
off()       { lua "hl.monitor({ output = \"$1\", disabled = true })"; }

# ── estado ───────────────────────────────────────────────────────────────
active()  { hyprctl -j monitors     2>/dev/null | jq -e --arg n "$1" 'any(.name == $n)' >/dev/null; }
present() { hyprctl -j monitors all 2>/dev/null | jq -e --arg n "$1" 'any(.name == $n)' >/dev/null; }

state() {
    local m=0 v=0
    active "$MAIN" && m=1
    active "$VERT" && v=1
    if   (( m && v )); then echo both
    elif (( m ));       then echo dp
    elif (( v ));       then echo hdmi
    else                     echo none
    fi
}

# Devuelve los workspaces a su monitor según las reglas de monitor.lua
# (r[1-5] → DP-1, r[6-10] → HDMI-A-2). Se usa al restaurar ambas.
rehome() {
    local ws cur target
    while read -r ws cur; do
        if   [ "$ws" -ge 1 ] && [ "$ws" -le 5 ];  then target="$MAIN"
        elif [ "$ws" -ge 6 ] && [ "$ws" -le 10 ]; then target="$VERT"
        else continue; fi
        [ "$cur" = "$target" ] && continue
        present "$target" || continue
        dsp "hl.dsp.workspace.move({ workspace = $ws, monitor = \"$target\" })"
    done < <(hyprctl -j workspaces 2>/dev/null | jq -r '.[] | select(.id >= 1 and .id <= 10) | "\(.id) \(.monitor)"')
}

# Si un monitor volvió sin workspaces, le habilita el suyo por defecto.
ensure_ws() { # $1 = monitor, $2 = workspace por defecto
    present "$1" || return 0
    local n
    n=$(hyprctl -j workspaces 2>/dev/null | jq --arg m "$1" '[.[] | select(.id >= 1 and .id <= 10) | select(.monitor == $m)] | length')
    [ "$n" -gt 0 ] && return 0
    dsp "hl.dsp.focus({ workspace = $2 })"
}

# ── modos ────────────────────────────────────────────────────────────────
mode_both() {
    present "$MAIN" && main_spec "1080x0"
    present "$VERT" && vert_spec
    rehome
    ensure_ws "$MAIN" 1
    ensure_ws "$VERT" 6
    return 0
}

mode_dp() {
    present "$MAIN" || { notify "DP-1 no está conectado"; return 1; }
    present "$VERT" && off "$VERT"
    main_spec "0x0"
    return 0
}

mode_hdmi() {
    present "$VERT" || { notify "HDMI-A-2 no está conectado"; return 1; }
    present "$MAIN" && main_spec "1080x0"   # correr la principal antes de superponer
    vert_spec
    present "$MAIN" && off "$MAIN"
    return 0
}

apply() {
    case "$1" in
        both|ambas)     mode_both ;;
        dp|principal)   mode_dp ;;
        hdmi|vertical)  mode_hdmi ;;
        *) exit 2 ;;
    esac || exit 1

    sleep 0.4
    local got; got=$(state)
    case "$1" in
        both|ambas)     [ "$got" = both ] || { notify "No se pudo activar ambas (estado: $got)"; exit 1; } ;;
        dp|principal)   [ "$got" = dp   ] || { notify "No se pudo dejar solo la principal (estado: $got)"; exit 1; } ;;
        hdmi|vertical)  [ "$got" = hdmi ] || { notify "No se pudo dejar solo la vertical (estado: $got)"; exit 1; } ;;
    esac

    case "$1" in
        both|ambas)     notify "Ambas pantallas" ;;
        dp|principal)   notify "Solo principal — vertical libre" ;;
        hdmi|vertical)  notify "Solo vertical — principal libre" ;;
    esac
}

case "${1:-cycle}" in
    status)  state ;;
    cycle|toggle) case "$(state)" in
                      both) apply dp ;;
                      dp)   apply hdmi ;;
                      *)    apply both ;;
                  esac ;;
    both|ambas|dp|principal|hdmi|vertical) apply "$1" ;;
    -h|--help|help) sed -n '2,12p' "$0" ; exit 0 ;;
    *) echo "uso: ${0##*/} [both|dp|hdmi|cycle|status]" >&2; exit 2 ;;
esac
