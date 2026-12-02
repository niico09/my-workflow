#!/usr/bin/env bash
# snap.sh — Aero Snap style window placement for Hyprland.
#
# Usage:
#   snap.sh l|r|top|bottom      vertical / horizontal halves
#   snap.sh t1|t2|t3            thirds (left, centre, right)
#   snap.sh q1|q2|q3|q4         quadrants (TL, TR, BL, BR)
#   snap.sh max                 maximise (toggle, keeps the bar visible)
#   snap.sh restore             un-maximise, or return a snapped window to tiling
#   snap.sh minimize            hide the window (see minimize.sh)
#
# Semantics verified against Hyprland 0.56.2 (config Lua):
#   - hl.dsp.window.resize({x,y,relative=false}) sets an absolute size
#   - hl.dsp.window.move({x,y,relative=false})   sets an absolute position
#   - resize keeps the window centre, so ALWAYS resize before moving
#   - fullscreen_state {internal=1,client=1} maximises to the usable area (bar reserved, no gaps)
#   - monitor.reserved is [left, top, right, bottom]
#   - transform 1|3|5|7 rotate the layout, so width/height must be swapped
set -u

SCRIPTS="$HOME/.config/hypr/scripts"

# ── active window ─────────────────────────────────────────────────────────
WIN=$(hyprctl activewindow -j 2>/dev/null)
[ -z "$WIN" ] && exit 0
printf '%s' "$WIN" | jq -e '.address' >/dev/null 2>&1 || exit 0

ADDR=$(printf '%s' "$WIN" | jq -r '.address')
MI=$(printf '%s'   "$WIN" | jq -r '.monitor')
ATX=$(printf '%s'  "$WIN" | jq -r '.at[0]')
ATY=$(printf '%s'  "$WIN" | jq -r '.at[1]')
ATW=$(printf '%s'  "$WIN" | jq -r '.size[0]')
ATH=$(printf '%s'  "$WIN" | jq -r '.size[1]')
FS=$(printf '%s'   "$WIN" | jq -r '.fullscreen')

# ── monitor geometry (layout coordinates) ─────────────────────────────────
MON=$(hyprctl -j monitors | jq -c ".[$MI]")
MX=$(jq -r '.x' <<<"$MON"); MY=$(jq -r '.y' <<<"$MON")
TR=$(jq -r '.transform' <<<"$MON")
MW=$(jq -r '.width' <<<"$MON"); MH=$(jq -r '.height' <<<"$MON")
case "$TR" in 1|3|5|7) T=$MW; MW=$MH; MH=$T ;; esac

RES=$(jq -c '.reserved' <<<"$MON")
RL=$(jq -r '.[0]' <<<"$RES"); RT=$(jq -r '.[1]' <<<"$RES")
RR=$(jq -r '.[2]' <<<"$RES"); RB=$(jq -r '.[3]' <<<"$RES")

GAP=$(hyprctl getoption general:gaps_out | grep -oE '[0-9]+' | head -1)
BD=$(hyprctl getoption general:border_size | head -1 | awk '{print $NF}')
GAP=${GAP:-12}; BD=${BD:-2}

# usable area, expressed in the same coordinates as window.at / window.size
UX=$(( MX + RL + GAP + BD ))
UY=$(( MY + RT + GAP + BD ))
UW=$(( MW - RL - RR - 2*GAP - 2*BD ))
UH=$(( MH - RT - RB - 2*GAP - 2*BD ))

# ── actions that do not need a grid ───────────────────────────────────────
case "${1:-}" in
    max)
        if [ "$FS" = "0" ]; then
            hyprctl dispatch "hl.dsp.window.fullscreen_state({ window = \"address:$ADDR\", action = \"set\", internal = 1, client = 1 })" >/dev/null
        else
            hyprctl dispatch "hl.dsp.window.fullscreen_state({ window = \"address:$ADDR\", action = \"set\", internal = 0, client = 0 })" >/dev/null
        fi
        exit 0
        ;;
    restore)
        if [ "$FS" != "0" ]; then
            hyprctl dispatch "hl.dsp.window.fullscreen_state({ window = \"address:$ADDR\", action = \"set\", internal = 0, client = 0 })" >/dev/null
        else
            hyprctl dispatch "hl.dsp.window.float({ window = \"address:$ADDR\", action = \"disable\" })" >/dev/null
        fi
        exit 0
        ;;
    min|minimize)
        # Windows behaviour for Super+Alt+Down: un-maximise when maximised,
        # otherwise hide the window. minimise-window.sh is shared with the
        # Waybar window buttons (see ~/.config/hypr/scripts/minimize-window.sh).
        if [ "$FS" != "0" ]; then
            hyprctl dispatch "hl.dsp.window.fullscreen_state({ window = \"address:$ADDR\", action = \"set\", internal = 0, client = 0 })" >/dev/null
        else
            exec "$SCRIPTS/minimize-window.sh" min
        fi
        exit 0
        ;;
    l)      set -- 2 1 0 0 ;;
    r)      set -- 2 1 1 0 ;;
    top)    set -- 1 2 0 0 ;;
    bottom) set -- 1 2 0 1 ;;
    t1)     set -- 3 1 0 0 ;;
    t2)     set -- 3 1 1 0 ;;
    t3)     set -- 3 1 2 0 ;;
    q1)     set -- 2 2 0 0 ;;
    q2)     set -- 2 2 1 0 ;;
    q3)     set -- 2 2 0 1 ;;
    q4)     set -- 2 2 1 1 ;;
    *)
        echo "snap.sh: unknown action '${1:-}'" >&2
        exit 2
        ;;
esac

# ── grid placement ────────────────────────────────────────────────────────
N=$1; M=$2; I=$3; J=$4
CW=$(( (UW - (N-1)*GAP) / N ))
CH=$(( (UH - (M-1)*GAP) / M ))
X=$(( UX + I*(CW+GAP) ))
Y=$(( UY + J*(CH+GAP) ))

# already there -> second press sends the window back to the layout
dX=$(( ATX - X )); dX=${dX#-}
dY=$(( ATY - Y )); dY=${dY#-}
dW=$(( ATW - CW )); dW=${dW#-}
dH=$(( ATH - CH )); dH=${dH#-}
if [ "$dX" -le 8 ] && [ "$dY" -le 8 ] && [ "$dW" -le 12 ] && [ "$dH" -le 12 ]; then
    hyprctl dispatch "hl.dsp.window.float({ window = \"address:$ADDR\", action = \"disable\" })" >/dev/null
    exit 0
fi

# Con "maximizar al abrir" activo, soltar el maximizado antes de acomodar.
[ "$FS" != "0" ] && hyprctl dispatch "hl.dsp.window.fullscreen_state({ window = \"address:$ADDR\", action = \"set\", internal = 0, client = 0 })" >/dev/null
hyprctl dispatch "hl.dsp.window.float({ window = \"address:$ADDR\", action = \"enable\" })" >/dev/null
hyprctl dispatch "hl.dsp.window.resize({ window = \"address:$ADDR\", x = $CW, y = $CH, relative = false })" >/dev/null
hyprctl dispatch "hl.dsp.window.move({ window = \"address:$ADDR\", x = $X, y = $Y, relative = false })" >/dev/null
