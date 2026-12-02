#!/usr/bin/env bash
# taskview.sh — "Task View" (Win+Tab): vista general de escritorios y ventanas.
# Muestra todos los espacios de trabajo y todas las ventanas (no solo las del
# espacio activo). Seleccionar un espacio lo enfoca; seleccionar una ventana
# cambia a su espacio y la enfoca.
set -u

THEME="$HOME/.config/rofi/dark.rasi"

PAYLOAD=()
LABELS=()

add() { # add <payload> <label>
    PAYLOAD+=("$1")
    LABELS+=("[$(( ${#PAYLOAD[@]} - 1 ))]  $2")
}

# ── espacios de trabajo (normales, con y sin ventanas) ────────────────────
mapfile -t WS < <(hyprctl -j workspaces | jq -r '
    [ .[] | select(.id > 0) ] | sort_by(.id) | .[]
    | "\(.id)\t\(.name)\t\(.windows)"')

for row in "${WS[@]}"; do
    id=${row%%$'\t'*}
    rest=${row#*$'\t'}
    name=${rest%%$'\t'*}
    count=${rest#*$'\t'}
    add "ws:$name" "  Espacio $id  ($count ventana(s))"
done

# ── todas las ventanas, agrupadas por espacio ─────────────────────────────
mapfile -t WIN < <(hyprctl -j clients | jq -r '
    [ .[] | select(.mapped == true and .hidden == false) ]
    | sort_by(.workspace.id, .focusHistoryID)
    | .[]
    | "\(.address)\t\(.workspace.name)\t\(.class)\t\((.title // "") | gsub("\t"; " ") | gsub("\n"; " "))"')

for row in "${WIN[@]}"; do
    addr=${row%%$'\t'*}
    r=${row#*$'\t'}
    ws=${r%%$'\t'*}
    r=${r#*$'\t'}
    cls=${r%%$'\t'*}
    title=${r#*$'\t'}
    [ -z "$title" ] && title=$cls
    add "addr:$addr" "  $ws  │  $cls  —  $title"
done

[ "${#PAYLOAD[@]}" -eq 0 ] && exit 0

SEL=$(printf '%s\n' "${LABELS[@]}" | rofi -dmenu -i \
        -p "Task View" -theme "$THEME" -no-custom -lines 12)
[ -z "$SEL" ] && exit 0

IDX=$(grep -o '^\[[0-9]*\]' <<<"$SEL" | tr -d '[]')
[ -z "$IDX" ] && exit 0

ACTION=${PAYLOAD[$IDX]}
case "$ACTION" in
    ws:*)   hyprctl dispatch "hl.dsp.focus({ workspace = \"${ACTION#ws:}\" })"    >/dev/null ;;
    addr:*) hyprctl dispatch "hl.dsp.focus({ window = \"address:${ACTION#addr:}\" })" >/dev/null ;;
esac
