#!/usr/bin/env bash
# ┏━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┓
# ┃  show-desktop.sh — botón "Escritorio": oculta TODAS las ventanas        ┃
# ┃  (minimizar) y las devuelve a su sitio con un segundo clic              ┃
# ┗━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┛
#
# Hyprland no tiene dispatcher de "minimizar": la receta oficial de la wiki
# es mandar las ventanas a un workspace especial (special:desktop), que
# queda fuera de pantalla. Aquí se guarda en un archivo DÓNDE estaba cada
# ventana, para poder devolverlas exactamente a su espacio de trabajo con
# el segundo clic.
#
# Uso:
#   show-desktop.sh            (o ... toggle)  → alterna ocultar / restaurar
#   show-desktop.sh status     → JSON con el estado, para Waybar
#
# Botón en Waybar (~/.config/waybar/config):
#   "custom/desktop": {
#       "format": "{}",
#       "return-type": "json",
#       "exec": "~/.config/hypr/scripts/show-desktop.sh status",
#       "interval": 3,
#       "signal": 12,
#       "on-click": "~/.config/hypr/scripts/show-desktop.sh toggle"
#   }
#
# Atajo de teclado (~/.config/hypr/config/user-config.lua):
#   bindd = $mainMod, D, Mostrar el escritorio, exec, ~/.config/hypr/scripts/show-desktop.sh toggle

STATE="${XDG_RUNTIME_DIR:-/tmp}/hypr-show-desktop-${UID}.state"
SPECIAL="special:desktop"     # "pila" donde se guardan las ventanas ocultas
ICON="󰍹"                      # nf-md-monitor
BAR_SIGNAL=12                 # pkill -SIGRTMIN+12 waybar → refresca el botón

# ── Workspaces que hay AHORA en pantalla (el activo de cada monitor) ───────
# No se tocan los especiales (scratchpads): si se vaciaran mientras están
# abiertos, al restaurarlas acabarían en un workspace especial cerrado, o
# sea, invisibles.
workspaces_visibles() {
    hyprctl monitors -j | jq -c '[ .[] | .activeWorkspace.name ]'
}

# ── Workspaces especiales ABIERTOS en pantalla ──────────────────────────────
# Hyprland pinta el workspace especial encima del workspace activo del
# monitor, así que sus ventanas también están a la vista: es lo que hace
# ver "minimizar" (special:minimized, minimize-window.sh) y los scratchpads.
# Sin esto el botón no ve esas ventanas: con todo el sistema en la pila de
# minimizar, "ocultar" no encontraba nada que ocultar y salía en silencio.
# special:desktop queda FUERA: es donde guardamos lo que ya ocultamos.
especiales_abiertos() {
    hyprctl monitors -j | jq -c --arg propio "$SPECIAL" '
        [ .[] | (.specialWorkspace.name // "") | select(length > 0 and . != $propio) ] | unique'
}

# ── Ventanas visibles en esos workspaces → "dirección workspace" ────────────
# Visible = workspace activo de cualquier monitor  O  especial abierto.
# (Antes exigía .workspace.id >= 0, lo que descartaba cualquier especial:
# por eso la pila de minimizar era invisible para el botón.)
ventanas_visibles() {
    local ws esp
    ws=$(workspaces_visibles) || return 1
    esp=$(especiales_abiertos) || return 1
    hyprctl clients -j | jq -r --argjson ws "$ws" --argjson esp "$esp" '
        [ .[]
          | select(.mapped and (.hidden | not))
          | select(.workspace.name as $n
                   | (($ws  | index($n)) != null)
                  or (($esp | index($n)) != null)) ]
        | .[] | "\(.address) \(.workspace.name)"'
}

notificar_waybar() {
    pkill -SIGRTMIN+"$BAR_SIGNAL" waybar 2>/dev/null || true
}

# ══════════════════════════════════════════════════════════════════════════
#  OCULTAR — todas las ventanas visibles → special:desktop
# ══════════════════════════════════════════════════════════════════════════
ocultar() {
    local lista addr ws batch="" guardar=""
    lista=$(ventanas_visibles) || return 1

    # Nada en pantalla → no hay nada que ocultar (y no escribimos estado).
    [[ -n "$lista" ]] || return 2

    while IFS=' ' read -r addr ws; do
        [[ -n "$addr" && -n "$ws" ]] || continue
        batch+="dispatch hl.dsp.window.move({ workspace = \"$SPECIAL\", window = \"address:$addr\", follow = false });"
        guardar+="$addr $ws"$'\n'
    done <<< "$lista"

    if hyprctl --batch "$batch" >/dev/null 2>&1; then
        printf '%s' "$guardar" > "$STATE.tmp" && mv "$STATE.tmp" "$STATE"
        notificar_waybar
        return 0
    fi
    return 1
}

# ══════════════════════════════════════════════════════════════════════════
#  RESTAURAR — cada ventana vuelve al workspace del que vino
# ══════════════════════════════════════════════════════════════════════════
restaurar() {
    local addr ws batch="" existentes esp_abiertos e
    local -A especiales=()
    [[ -s "$STATE" ]] || return 2

    # Las ventanas cerradas mientras estaban ocultas se ignoran.
    existentes=$(hyprctl clients -j | jq -r '.[].address')

    while IFS=' ' read -r addr ws; do
        [[ -n "$addr" && -n "$ws" ]] || continue
        grep -qxF "$addr" <<< "$existentes" || continue
        batch+="dispatch hl.dsp.window.move({ workspace = \"$ws\", window = \"address:$addr\", follow = false });"
        # Origen especial (ventana que estaba en la pila de minimizar a la
        # vista): mover en silencio NO reabre ese workspace, así que hay que
        # reabrirlo después o la ventana volvería a quedar fuera de pantalla.
        [[ "$ws" == special:* ]] && especiales["$ws"]=1
    done < "$STATE"

    [[ -n "$batch" ]] && hyprctl --batch "$batch" >/dev/null 2>&1

    if ((${#especiales[@]} > 0)); then
        esp_abiertos=$(especiales_abiertos)
        for e in "${!especiales[@]}"; do
            jq -e --arg e "$e" 'any(.[]; . == $e)' <<<"$esp_abiertos" >/dev/null 2>&1 && continue
            hyprctl dispatch "hl.dsp.workspace.toggle_special(\"${e#special:}\")" >/dev/null 2>&1
        done
    fi

    rm -f "$STATE"
    notificar_waybar
    return 0
}

# ══════════════════════════════════════════════════════════════════════════
#  ESTADO — JSON que Waybar muestra como icono + tooltip
# ══════════════════════════════════════════════════════════════════════════
estado() {
    local ocultas=0 existentes="" addr
    local clase="" texto_tip

    if [[ -s "$STATE" ]]; then
        existentes=$(hyprctl clients -j | jq -r '.[].address')
        while read -r addr; do
            [[ -n "$addr" ]] || continue
            grep -qxF "$addr" <<< "$existentes" && ocultas=$((ocultas + 1))
        done < <(cut -d' ' -f1 "$STATE")

        # Auto-limpieza: si ya no queda ninguna ventana oculta, el botón
        # vuelve a su estado normal sin necesidad de un clic.
        if (( ocultas == 0 )); then
            rm -f "$STATE"
        else
            clase="active"
        fi
    fi

    if [[ -n "$clase" ]]; then
        texto_tip="Escritorio en pantalla — $ocultas ventana(s) oculta(s)
Clic para restaurarlas"
    else
        texto_tip="Mostrar el escritorio
Clic para ocultar todas las aplicaciones"
    fi

    # Waybar lee la salida línea a línea: tiene que ser JSON en UNA sola línea
    jq -c -n --arg text "$ICON" --arg class "$clase" --arg tip "$texto_tip" \
        '{text: $text, class: $class, tooltip: $tip}'
}

# ══════════════════════════════════════════════════════════════════════════
case "${1:-toggle}" in
    toggle)
        if [[ -s "$STATE" ]]; then restaurar; else ocultar; fi
        ;;
    status|estado)
        estado
        ;;
    show|ocultar)   ocultar ;;
    restore|restaurar) restaurar ;;
    *)
        echo "Uso: ${0##*/} [toggle|status|ocultar|restaurar]" >&2
        exit 64
        ;;
esac
