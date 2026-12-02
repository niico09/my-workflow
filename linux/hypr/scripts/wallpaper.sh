#!/usr/bin/env bash
# ┏━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┓
# ┃  wallpaper.sh — gestiona el fondo de pantalla (swaybg) bajo Hyprland    ┃
# ┗━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┛
#
#   wallpaper.sh restore        arranca swaybg con el último fondo guardado
#   wallpaper.sh random         elige una imagen al azar y la aplica
#   wallpaper.sh <ruta/imagen>  aplica una imagen concreta
#
# swaybg no admite cambiar la imagen en caliente, así que "aplicar" significa
# reiniciarlo. La ruta elegida queda en ~/.local/state/hypr/wallpaper para que
# sobreviva a los reinicios de sesión (lo lee el autostart).

STATE_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/hypr"
STATE_FILE="$STATE_DIR/wallpaper"
DEFAULT_WALL="/usr/share/wallpapers/cachyos-wallpapers/Skyscraper.png"
WALL_DIR="/usr/share/wallpapers/cachyos-wallpapers"

current() { cat "$STATE_FILE" 2>/dev/null || printf '%s' "$DEFAULT_WALL"; }

apply() {
    local img="$1" quiet="${2:-}"

    if [[ ! -f "$img" ]]; then
        [[ -z "$quiet" ]] && notify-send -u critical "Fondo de pantalla" "No existe: $img" 2>/dev/null
        return 1
    fi

    mkdir -p "$STATE_DIR"
    printf '%s\n' "$img" >"$STATE_FILE"

    # Reinicio de swaybg: se retira la capa de fondo y se vuelve a montar.
    pkill -x swaybg 2>/dev/null
    sleep 0.2
    swaybg -o '*' -i "$img" -m fill </dev/null >/dev/null 2>&1 &

    [[ -z "$quiet" ]] && notify-send "Fondo de pantalla" "$(basename "$img")" 2>/dev/null
    return 0
}

random_wall() {
    local imgs=() img prev i
    mapfile -d '' -t imgs < <(
        find "$WALL_DIR" -maxdepth 2 -type f \
            \( -iname '*.png' -o -iname '*.jpg' -o -iname '*.jpeg' \
               -o -iname '*.webp' -o -iname '*.bmp' \) -print0 2>/dev/null
    )

    if ((${#imgs[@]} == 0)); then
        notify-send -u critical "Fondo de pantalla" "Sin imágenes en $WALL_DIR" 2>/dev/null
        return 1
    fi

    # Evita repetir el fondo actual si hay más de una opción.
    prev="$(current)"
    if ((${#imgs[@]} > 1)); then
        for _ in 1 2 3 4 5; do
            img="${imgs[RANDOM % ${#imgs[@]}]}"
            [[ "$img" != "$prev" ]] && break
        done
    fi

    apply "${img:-${imgs[RANDOM % ${#imgs[@]}]}}"
}

case "${1:-restore}" in
    restore) apply "$(current)" quiet ;;
    random)  random_wall ;;
    *)       apply "$1" ;;
esac
