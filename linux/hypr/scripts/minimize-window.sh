#!/usr/bin/env bash
# ┏━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┓
# ┃  minimize-window.sh — botón "minimizar" de Waybar (— □ ×)              ┃
# ┗━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┛
#
# Hyprland NO tiene dispatcher de minimize (hyprwm/Hyprland#9844): la receta
# de la comunidad es mandar la ventana a un workspace especial
# (special:minimized), que queda fuera de pantalla. Aquí se guarda en un
# archivo DÓNDE estaba cada ventana para poder devolverla exactamente a su
# sitio — mismo enfoque que show-desktop.sh, pero sólo para la ventana activa.
#
# FUENTE DE VERDAD: lo que Hyprland reporta en special:minimized. El state
# file sólo recuerda el workspace de origen de cada ventana; si ésta sale de
# la pila por otro camino (taskbar, otro atajo, a mano), su línea es basura y
# se purga. Si se contara el archivo, el botón quedaría "presionado" para
# siempre — así NO se desincroniza nunca.
#
# Uso:
#   minimize-window.sh min          → minimiza la ventana activa
#   minimize-window.sh restore      → devuelve todo lo minimizado
#   minimize-window.sh status [min|max|close] → JSON que Waybar pinta
#
# Botones en Waybar: ~/.config/waybar/config → custom/wmin / wmax / wclose
# Atajos: user-config.lua → Super+Alt+minus (minimizar), Super+Alt+equal (restaurar)

STATE="${XDG_RUNTIME_DIR:-/tmp}/hypr-minimize-${UID}.state"
SPECIAL="special:minimized"
DESKTOP_STATE="${XDG_RUNTIME_DIR:-/tmp}/hypr-show-desktop-${UID}.state" # show-desktop.sh
DESKTOP_SPECIAL="special:desktop"
BAR_SIGNAL=13# pkill -SIGRTMIN+13 waybar → refresca los botones de ventana

notificar_waybar() {
    pkill -SIGRTMIN+"$BAR_SIGNAL" waybar 2>/dev/null || true
}

# ── Direcciones vivas que Hyprland tiene AHORA en la pila ──────────────────
en_pila() {
    hyprctl -j clients | jq -r --arg s "$SPECIAL" '
        [ .[] | select(.mapped and (.hidden | not)) | select(.workspace.name == $s) ]
        | .[].address'
}

# ── Borra del state lo que ya no está en la pila ───────────────────────────
# Caso que rompía el botón: la ventana se restaura por otra vía y la línea
# queda huérfana contando como "minimizada" a una ventana que está en pantalla.
purgar_state() {
    local vivas=$1 addr ws tmp=""
    [[ -s "$STATE" ]] || { rm -f "$STATE"; return 0; }
    while IFS=' ' read -r addr ws; do
        [[ -n "$addr" && -n "$ws" ]] || continue
        grep -qxF "$addr" <<<"$vivas" || continue # ya no está en la pila
        tmp+="$addr $ws"$'\n'
    done <"$STATE"
    if [[ -n "$tmp" ]]; then
        printf '%s' "$tmp" >"$STATE.tmp" && mv "$STATE.tmp" "$STATE"
    else
        rm -f "$STATE"
    fi
}

# Quita una ventana del state de show-desktop.sh (si queda vacío, lo borra).
soltar_de_escritorio() {
    local addr=$1 resto
    [[ -f "$DESKTOP_STATE" ]] || return 0
    resto=$(grep -v "^$addr " "$DESKTOP_STATE" || true)
    if [[ -n "$resto" ]]; then
        printf '%s\n' "$resto" >"$DESKTOP_STATE.tmp" && mv "$DESKTOP_STATE.tmp" "$DESKTOP_STATE"
    else
        rm -f "$DESKTOP_STATE"
    fi
}

# Las reglas de ventana solo se aplican al abrir: una ventana restaurada
# vuelve en mosaico. Se la maximiza (fullscreen 1: mantiene gaps y barra)
# para que no comparta pantalla con otra. Las flotantes no se tocan.
maximizar() {
    local addr=$1 estado
    hyprctl dispatch "hl.dsp.focus({ window = \"address:$addr\" })" >/dev/null 2>&1 || return 0
    estado=$(hyprctl -j activewindow | jq -r '"\(.floating) \(.fullscreen)"')
    [[ "$estado" == "false 0" ]] && hyprctl dispatch "hl.dsp.window.fullscreen({ mode = \"maximized\", action = \"set\" })" >/dev/null 2>&1
    return 0
}

# Devuelve UNA ventana minimizada a su workspace de origen (o al actual).
restaurar_activa() {
    local addr=$1 ws
    ws=$(awk -v a="$addr" '$1 == a { print $2; exit }' "$STATE" 2>/dev/null)
    [[ -n "$ws" ]] || ws=$(hyprctl -j activeworkspace | jq -r '.name // empty')
    hyprctl dispatch "hl.dsp.window.move({ workspace = \"$ws\", window = \"address:$addr\", follow = false })" >/dev/null 2>&1 || return 1
    maximizar "$addr"
    purgar_state "$(en_pila)"
    notificar_waybar
}

# ══════════════════════════════════════════════════════════════════════════
#  MINIMIZAR — ventana activa → special:minimized (guardando su workspace)
# ══════════════════════════════════════════════════════════════════════════
minimizar() {
    local addr ws
    addr=$(hyprctl -j activewindow | jq -r '.address // empty')
    ws=$(hyprctl -j activewindow | jq -r '.workspace.name // empty')

    [[ -n "$addr" && -n "$ws" ]] || return 2 # sin ventana activa

    # El foco cayó en una ventana ya minimizada: el atajo la devuelve a su
    # sitio en vez de salir en silencio (parecía que Super+M "dejaba de andar").
    [[ "$ws" == "$SPECIAL" ]] && { restaurar_activa "$addr"; return; }
    local origen=$ws
    if [[ "$ws" == "$DESKTOP_SPECIAL" ]]; then
        # Modo escritorio: el origen real lo guarda show-desktop.sh. Se traspasa
        # a nuestro state y se borra del suyo, para que "restaurar escritorio"
        # no la saque de special:minimized.
        origen=$(awk -v a="$addr" '$1 == a { print $2; exit }' "$DESKTOP_STATE" 2>/dev/null)
        [[ -n "$origen" ]] || origen=$(hyprctl -j workspaces | jq -r '[.[] | select(.id > 0)] | sort_by(.id) | .[0].name // "1"')
        soltar_de_escritorio "$addr"
    elif [[ "$ws" == special:* ]]; then
        return 2 # otra pila (scratchpad): nada que hacer
    fi

    # Sin duplicados: una ventana ya minimizada no se vuelve a apuntar.
    grep -q "^$addr " "$STATE" 2>/dev/null || printf '%s %s\n' "$addr" "$origen" >>"$STATE"

    hyprctl dispatch "hl.dsp.window.move({ workspace = \"$SPECIAL\", window = \"address:$addr\", follow = false })" >/dev/null 2>&1 || return 1

    # Si special:minimized quedó abierto (p. ej. al enfocar una ventana
    # minimizada desde el dock), la ventana recién enviada seguiría a la vista.
    if hyprctl -j monitors | jq -e --arg s "$SPECIAL" 'any(.[]; .specialWorkspace.name == $s)' >/dev/null; then
        hyprctl dispatch "hl.dsp.workspace.toggle_special(\"${SPECIAL#special:}\")" >/dev/null 2>&1
    fi

    # "silent" no mueve el foco: la ventana escondida seguiría siendo la
    # activa y el siguiente atajo actuaría sobre ella. Se enfoca la última
    # ventana visible usada del mismo workspace.
    local siguiente
    siguiente=$(hyprctl -j clients | jq -r --arg ws "$ws" '
        [ .[] | select(.mapped and (.hidden | not) and .workspace.name == $ws) ]
        | sort_by(.focusHistoryID) | .[0].address // empty')
    [[ -z "$siguiente" ]] || hyprctl dispatch "hl.dsp.focus({ window = \"address:$siguiente\" })" >/dev/null 2>&1

    notificar_waybar
}

# ══════════════════════════════════════════════════════════════════════════
#  RESTAURAR — cada ventana vuelve al workspace del que vino
# ══════════════════════════════════════════════════════════════════════════
# Itera sobre lo que Hyprland tiene en la pila (no sobre el archivo), así
# también recupera ventanas que entraron a la pila sin pasar por este script.
restaurar() {
    local addr ws batch="" vivas actual
    vivas=$(en_pila)

    if [[ -z "$vivas" ]]; then
        rm -f "$STATE" # estado huérfano: no hay nada que restaurar
        notificar_waybar
        return 2
    fi

    actual=$(hyprctl -j activeworkspace | jq -r '.name // empty')

    while IFS=' ' read -r addr; do
        [[ -n "$addr" ]] || continue
        ws=$(awk -v a="$addr" '$1 == a { print $2; exit }' "$STATE" 2>/dev/null)
        [[ -n "$ws" ]] || ws=$actual # sin registro (entró a mano) → workspace actual
        batch+="dispatch hl.dsp.window.move({ workspace = \"$ws\", window = \"address:$addr\", follow = false });"
    done <<<"$vivas"

    [[ -n "$batch" ]] && hyprctl --batch "$batch" >/dev/null 2>&1

    while IFS=' ' read -r addr; do
        [[ -n "$addr" ]] && maximizar "$addr"
    done <<<"$vivas"

    rm -f "$STATE"
    notificar_waybar
}

# ══════════════════════════════════════════════════════════════════════════
#  ESTADO — JSON (texto + tooltip + clase) que Waybar muestra por botón
# ══════════════════════════════════════════════════════════════════════════
estado() {
    local que="${1:-min}" icono="–" clase="" tip addr vivas existentes="" n=0

    case "$que" in
    max)
        icono="□"
        # fullscreen: 1 = maximizado (mantiene gaps y barra), 0 = normal.
        [[ "$(hyprctl -j activewindow | jq -r '.fullscreen // 0')" == "1" ]] && clase="active"
        tip="Maximizar / restaurar la ventana activa"
        ;;
    close)
        icono="×"
        tip="Cerrar la ventana activa"
        ;;
    min)
        # Cuenta lo que Hyprland dice, no el archivo; y mientras tanto purga
        # las líneas de ventanas que ya volvieron a pantalla por otra vía.
        vivas=$(en_pila)
        purgar_state "$vivas"
        n=$(grep -c . <<<"$vivas" || true)
        ((n > 0)) && clase="active"

        if ((n > 0)); then
            tip="Minimizada(s): $n
Clic derecho para restaurar  ·  Super+Alt+equal"
        else
            tip="Minimizar la ventana activa
Clic para minimizar  ·  Super+Alt+minus"
        fi
        ;;
    esac

    # Waybar lee la salida línea a línea: JSON en UNA sola línea.
    jq -c -n --arg text "$icono" --arg class "$clase" --arg tip "$tip" \
        '{text: $text, class: $class, tooltip: $tip}'
}

# ══════════════════════════════════════════════════════════════════════════
case "${1:-min}" in
min) minimizar ;;
restore | restaurar) restaurar ;;
status | estado) estado "${2:-min}" ;;
*)
    echo "Uso: ${0##*/} [min|restore|status min|max|close]" >&2
    exit 64
    ;;
esac
