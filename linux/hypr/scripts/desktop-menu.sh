#!/usr/bin/env bash
# ┏━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┓
# ┃  desktop-menu.sh — menú contextual del escritorio (clic derecho        ┃
# ┃  sobre el fondo vacío) para Hyprland                                   ┃
# ┗━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┛
#
# Enlazado en ~/.config/hypr/config/user-config.conf:
#
#     bindn = , mouse:273, exec, ~/.config/hypr/scripts/desktop-menu.sh
#
# "bindn" es un bind NO consumitivo: las aplicaciones siguen recibiendo su
# propio clic derecho. Aun así, para no interferir, este script se retira en
# cuanto detecta que el cursor NO está sobre el fondo vacío (hay una ventana,
# la barra de Waybar, u otra capa encima).

SCRIPTS="$HOME/.config/hypr/scripts"

# ── Apps — cámbialas aquí si lo prefieres ─────────────────────────────────
TERMINAL="foot"          # p. ej. konsole, alacritty, kitty

# Opciones del menú. El orden importa: la acción se decide por POSICIÓN.
ITEMS=(
    "🖥 Terminal"
    "📁 Explorador de archivos"
    "🚀 Lanzador de aplicaciones"
    "🖼 Fondo aleatorio"
    "🔄 Recargar configuración"
    "🔒 Bloquear pantalla"
    "⏻ Apagar / Reiniciar"
)

MENU_W=290                       # ancho del menú que recibe wofi (px)
MENU_H=$((${#ITEMS[@]} * 42 + 42))   # alto estimado del menú (px)
MENU_PAD=32                      # margen de seguridad: wofi añade ~24px de
                                  # margen+padding CSS alrededor del contenido

# ══════════════════════════════════════════════════════════════════════════
# 1 · Posición global del cursor
# ══════════════════════════════════════════════════════════════════════════
read -r CX CY < <(hyprctl cursorpos -j 2>/dev/null | jq -r '"\(.x) \(.y)"')
[[ "$CX" =~ ^[0-9]+$ && "$CY" =~ ^[0-9]+$ ]] || exit 0

# ══════════════════════════════════════════════════════════════════════════
# 2 · ¿Hay una capa (waybar, wofi, mako, wlogout…) bajo el cursor? → salir.
#     Se ignoran las capas de fondo ("wallpaper"), que también son capas y
#     cubren toda la pantalla.
# ══════════════════════════════════════════════════════════════════════════
if hyprctl layers -j 2>/dev/null | jq -e --argjson x "$CX" --argjson y "$CY" '
      [ .[] | .levels[] | .[]
        | select(.namespace != "wallpaper" and .namespace != "swaybg")
        | select($x >= .x and $x < (.x + .w) and $y >= .y and $y < (.y + .h)) ]
      | length > 0' >/dev/null 2>&1; then
    exit 0
fi

# ══════════════════════════════════════════════════════════════════════════
# 3 · ¿Hay una ventana bajo el cursor? → salir (no robarle el clic derecho)
# ══════════════════════════════════════════════════════════════════════════
if hyprctl clients -j 2>/dev/null | jq -e --argjson x "$CX" --argjson y "$CY" '
      [ .[] | select(.mapped and .visible and (.hidden | not))
        | select($x >= .at[0] and $x < (.at[0] + .size[0])
             and $y >= .at[1] and $y < (.at[1] + .size[1])) ]
      | length > 0' >/dev/null 2>&1; then
    exit 0
fi

# Si ya hay un wofi abierto, no apilamos otro menú.
pgrep -x wofi >/dev/null 2>&1 && exit 0

# ══════════════════════════════════════════════════════════════════════════
# 4 · Monitor bajo el cursor
#     · x/y            → origen del monitor en coordenadas de composición
#     · reserved[0/1]  → hueco que Hyprland deja libre para la barra
#                        (izquierda / superior). wofi se ancla a la esquina y
#                        el compositor lo empuja por debajo de ese hueco.
#     · transform      → 1 y 3 giran el monitor 90°/270°, así que el ancho y
#                        el alto lógicos van intercambiados.
# ══════════════════════════════════════════════════════════════════════════
read -r MONNAME MX MY RLEFT RTOP LOGW LOGH < <(
    hyprctl monitors -j 2>/dev/null | jq -r --argjson x "$CX" --argjson y "$CY" '
        ( [ .[]
            | (.reserved // [0, 0, 0, 0]) as $r
            | (if ((.transform // 0) % 2) == 1
               then [(.height / (.scale // 1)), (.width / (.scale // 1))]
               else [(.width / (.scale // 1)), (.height / (.scale // 1))]
               end) as $d
            | select($x >= .x and $x < (.x + $d[0])
                 and $y >= .y and $y < (.y + $d[1]))
            | "\(.name) \(.x) \(.y) \($r[0]) \($r[1]) \($d[0]) \($d[1])"
          ] | .[0] // "" )' 2>/dev/null
)

[[ "$MONNAME" =~ ^[A-Za-z0-9_-]+$ ]] || exit 0
[[ "$MX"    =~ ^-?[0-9]+$ ]] || MX=0
[[ "$MY"    =~ ^-?[0-9]+$ ]] || MY=0
[[ "$RLEFT" =~ ^[0-9]+$  ]] || RLEFT=0
[[ "$RTOP"  =~ ^[0-9]+$  ]] || RTOP=0
[[ "$LOGW"  =~ ^[0-9]+$  ]] || LOGW=1920
[[ "$LOGH"  =~ ^[0-9]+$  ]] || LOGH=1080

# ══════════════════════════════════════════════════════════════════════════
# 5 · Coordenadas locales del monitor (y que el menú no se salga de él)
# ══════════════════════════════════════════════════════════════════════════
DX=$((CX - MX))                 # posición deseada, relativa al monitor
DY=$((CY - MY))

((DX + MENU_W + MENU_PAD > LOGW)) && DX=$((LOGW - MENU_W - MENU_PAD))
((DY + MENU_H + MENU_PAD > LOGH)) && DY=$((LOGH - MENU_H - MENU_PAD))
((DX < 0)) && DX=0
((DY < 0)) && DY=0

# wofi se ancla a la esquina superior izquierda del monitor y Hyprland lo
# desplaza por debajo de la barra: hay que descontar ese hueco para que el
# menú acabe justo donde queremos.
LX=$((DX - RLEFT))
LY=$((DY - RTOP))
((LX < 0)) && LX=0
((LY < 0)) && LY=0

MON_ARGS=()
[[ -n "$MONNAME" ]] && MON_ARGS=(--monitor "$MONNAME")

# ══════════════════════════════════════════════════════════════════════════
# 6 · El menú
# ══════════════════════════════════════════════════════════════════════════
#
# WOFI_SHIM — wofi pide foco de teclado EXCLUSIVO al crear su capa, y
# Hyprland bloquea entonces TODO el foco del sistema mientras el menú está
# abierto: no puedes escribir ni seleccionar nada en otra aplicación.
# El shim reescribe ese único argumento del protocolo a ON_DEMAND: el menú
# ya no secuestra el foco (solo lo obtiene si haces clic sobre él).
# Verificado: sin el shim "focuswindow" es ignorado; con él, funciona.
WOFI_SHIM="$HOME/.config/hypr/lib/ondemand.so"

OUT=$(mktemp)
WOFI_PID=""
trap '[[ -n "$WOFI_PID" ]] && kill "$WOFI_PID" 2>/dev/null; rm -f "$OUT"' EXIT

printf '%s\n' "${ITEMS[@]}" | \
    env LD_PRELOAD="$WOFI_SHIM" wofi --dmenu \
        -D single_click=true \
        --location top_left \
        --xoffset "$LX" --yoffset "$LY" \
        "${MON_ARGS[@]}" \
        --prompt "Escritorio" \
        --hide-search --no-custom-entry --insensitive \
        --cache-file /dev/null \
        --lines "${#ITEMS[@]}" --width "$MENU_W" >"$OUT" 2>/dev/null &
WOFI_PID=$!

# ── Auto-cierre: si el cursor sale del menú, lo cerramos ────────────────
# Sin esto el panel se quedaría flotando sobre el escritorio tras hacer clic
# en otra parte. La tolerancia MARGIN absorbe el autoajuste que hace wofi
# cuando el menú queda pegado al borde de la pantalla.
TICK=0.2          # cadencia de sondeo (s)
GRACE=4           # ticks fuera del menú antes de cerrarlo (~0,8 s)
MARGIN=48         # píxeles de tolerancia alrededor del menú
outside=0
layers=""
n=0

while kill -0 "$WOFI_PID" 2>/dev/null; do
    ((n++))

    # La geometría varía solo durante los primeros instantes: la refrescamos
    # a menudo al principio y después, de vez en cuando, para no disparar el
    # consumo de CPU.
    if (( n <= 10 || n % 5 == 0 )); then
        layers=$(hyprctl layers -j 2>/dev/null | jq -r '
              [.[] | .levels[] | .[] | select(.namespace == "wofi")]
              | (.[0] // {"x": -1, "y": -1, "w": 0, "h": 0})
              | "\(.x) \(.y) \(.w) \(.h)"')
        read -r RX RY RW RH <<< "$layers"
        [[ "$RW" =~ ^[0-9]+$ ]] || RW=0
    fi

    # Todavía no existe la capa del menú: no cerramos nada.
    if (( RW <= 0 )); then sleep "$TICK"; continue; fi

    read -r px py < <(hyprctl cursorpos -j 2>/dev/null | jq -r '"\(.x) \(.y)"')
    if [[ ! "$px" =~ ^-?[0-9]+$ || ! "$py" =~ ^-?[0-9]+$ ]]; then
        sleep "$TICK"; continue
    fi

    if (( px < RX - MARGIN || px >= RX + RW + MARGIN ||
          py < RY - MARGIN || py >= RY + RH + MARGIN )); then
        ((outside++))
        if (( outside >= GRACE )); then
            kill "$WOFI_PID" 2>/dev/null
            break
        fi
    else
        outside=0
    fi

    sleep "$TICK"
done

wait "$WOFI_PID" 2>/dev/null
WOFI_PID=""

# El usuario ha pulsado Escape, ha salido con el cursor o ha cerrado el menú.
CHOICE=$(<"$OUT")
[[ -n "$CHOICE" ]] || exit 0

# Se localiza la opción elegida por POSICIÓN: así nunca falla por diferencias
# en el texto que devuelva wofi.
IDX=-1
for i in "${!ITEMS[@]}"; do
    [[ "${ITEMS[$i]}" == "$CHOICE" ]] && { IDX=$i; break; }
done
((IDX >= 0)) || exit 0

case "$IDX" in
    0) "$TERMINAL" & ;;
    1) dolphin & ;;
    2) wofi --show drun & ;;
    3) "$SCRIPTS/wallpaper.sh" random ;;
    4) hyprctl reload ;;
    5) hyprlock & ;;
    6) wlogout & ;;
esac

exit 0
