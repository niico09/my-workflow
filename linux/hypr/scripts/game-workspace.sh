#!/usr/bin/env bash
# ┏━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┓
# ┃  game-workspace.sh — esconder / recuperar un juego fullscreen           ┃
# ┗━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┛
#
# POR QUÉ EXISTE: minimizar un juego fullscreen de Proton con
# minimize-window.sh lo manda a special:minimized, que es un OVERLAY: el juego
# vuelve a reclamar fullscreen + foco a los ~2 s, y el traspaso del plano de
# scanout disparaba "Flip event timeout on head 0" (nv_flip == NULL) con el
# driver de NVIDIA — eso colgaba el compositor (ver config/variables.lua,
# render.direct_scanout). Acá el juego se manda a un workspace NORMAL y
# numerado: el compositor cambia de workspace y no toca geometría ni
# fullscreen de la ventana.
#
# Uso:
#   game-workspace.sh            → toggle (o "toggle")
#   game-workspace.sh volver     → ir al workspace del juego
#   game-workspace.sh esconder   → mandar la ventana activa ahí, sin seguirla
#
# Atajo: config/user-config.lua → Super+grave
# (Super+G ya lo usa keybinds.lua para sacar los gaps.)

WS="${GAME_WS:-10}" # workspace donde vive el juego

dsp() { hyprctl dispatch "$1" >/dev/null 2>&1; }

# ── ¿Quién vive en el workspace del juego? (direcciones, no nombres) ───────
en_juego() {
    hyprctl -j clients | jq -r --argjson w "$WS" '
        [ .[] | select(.mapped) | select(.workspace.id == $w) ] | .[].address'
}

# ── Ventana visible más reciente de un workspace (para devolver el foco) ───
# Mismo criterio que minimize-window.sh: se mira lo que Hyprland reporta.
siguiente_visible() {
    hyprctl -j clients | jq -r --argjson w "$1" '
        [ .[] | select(.mapped and (.hidden | not)) | select(.workspace.id == $w) ]
        | sort_by(.focusHistoryID) | .[0].address // empty'
}

ir_al_juego() { dsp "hl.dsp.focus({ workspace = \"$WS\" })"; }

# "silent" (follow = false) no mueve el foco: si era la única ventana del
# workspace, el foco quedaría sobre una ventana ya invisible.
esconder_activa() {
    local addr ws sig
    addr=$(hyprctl -j activewindow | jq -r '.address // empty')
    [[ -n "$addr" ]] || return 2 # sin ventana activa
    # Se toma el workspace ACTIVO, no `.workspace.id` de la ventana: una ventana
    # en un special (p. ej. special:minimized) trae workspace = {address,type,name}
    # SIN `id`, y un --argjson con la cadena vacía rompe el jq del refoco.
    ws=$(hyprctl -j activeworkspace | jq -r '.id // empty')
    dsp "hl.dsp.window.move({ workspace = \"$WS\", window = \"address:$addr\", follow = false })" || return 1
    if [[ -n "$ws" ]]; then
        sig=$(siguiente_visible "$ws")
        [[ -z "$sig" ]] || dsp "hl.dsp.focus({ window = \"address:$sig\" })"
    fi
    return 0
}

toggle() {
    local linea id nombre
    linea=$(hyprctl -j activeworkspace | jq -r '"\(.id)\t\(.name)"')
    id=${linea%%$'\t'*}
    nombre=${linea#*$'\t'}

    # 1. Ya estoy en el workspace del juego → volver al anterior
    #    (misc:workspace_back_and_forth = true en keybinds.lua).
    if [[ "$id" == "$WS" ]]; then
        dsp 'hl.dsp.focus({ workspace = "previous" })'
        return
    fi

    # 2. El juego sigue ahí → ir.
    if [[ -n "$(en_juego)" ]]; then
        ir_al_juego
        return
    fi

    # 3. Vacío y estoy en un overlay: no muevo nada (sacar ventanas de un
    #    special mientras está abierto las deja invisibles).
    [[ "$nombre" == special:* ]] && return 2

    # 4. Vacío y estoy en un workspace normal → aparcar la ventana activa.
    esconder_activa
}

case "${1:-toggle}" in
toggle) toggle ;;
volver) ir_al_juego ;;
esconder) esconder_activa ;;
*)
    echo "Uso: ${0##*/} [toggle|volver|esconder]" >&2
    exit 64
    ;;
esac
