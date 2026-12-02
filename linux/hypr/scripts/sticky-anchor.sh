#!/usr/bin/env bash
# sticky-anchor.sh — neutraliza la ventana ancla ("dummy") de la app sticky.
#
# POR QUÉ EXISTE
# `sticky` crea una ventana ancla de 1x1 (sticky.py: dummy_window) y la mueve a (-2,-2)
# para que quede invisible: es el padre transitorio de las notas y el que mantiene viva
# la aplicación. Hyprland, en su XWM, agranda a 800x800 toda ventana X11 menor a 2x2
# (src/xwayland/XWM.cpp, handleMapRequest: `if (SMALL && !overrideRedirect) configure(800,800)`).
# Resultado: un ventanal de 800x800 en la esquina superior izquierda de TODAS las
# workspaces (la regla la pinnea), comiéndose los clics de esa zona.
#
# EL FIX
# Volver a achicarla a 1x1. Como la app ya la movió a (-2,-2), queda 100% fuera de
# pantalla: invisible y sin capturar input.
#
# CÓMO LA DISTINGUE (criterio corregido el 2026-10-14)
# Los size hints SOLOS no alcanzan: un manager recién creado también pide mínimo 0x0
# (los hints se asientan en 433x118 recién cuando la ventana termina de realizarse), así
# que el criterio viejo achicaba el manager a 1x1 si corría en esa ventana de tiempo.
# Ahora, además de los hints, se exige una de estas dos condiciones:
#   - posición X<0 e Y<0: la app mueve el ancla a (-2,-2); el manager vive en (0,0)+; o
#   - tamaño exacto 800x800: el agrandado del XWM, por si el move todavía no se aplicó.
# Las notas no corren riesgo: su mínimo es 200x136, nunca matchean los hints.
#
# USO: se llama al arrancar la app (autostart y helper de apertura). Si no hay nada que
# arreglar, sale sola sin hacer ruido.
set -u

CLASS='sticky'
MAX_TRIES=25   # ~5 s de margen para que la app cree la ventana

i=0
while [ "$i" -lt "$MAX_TRIES" ]; do
    fixed=0

    for id in $(xdotool search --class "$CLASS" 2>/dev/null); do
        hints=$(xprop -id "$id" WM_NORMAL_HINTS 2>/dev/null) || continue

        case "$hints" in
            *"minimum size: 0 by 0"*) ;;
            *) continue ;;
        esac

        # Geometría actual de la ventana (setea X, Y, WIDTH, HEIGHT, ...).
        eval "$(xdotool getwindowgeometry --shell "$id" 2>/dev/null)"

        if { [ "${X:-0}" -lt 0 ] && [ "${Y:-0}" -lt 0 ]; } || \
           { [ "${WIDTH:-0}" -eq 800 ] && [ "${HEIGHT:-0}" -eq 800 ]; }; then
            if xdotool windowsize "$id" 1 1 2>/dev/null; then
                fixed=1
            fi
        fi
    done

    [ "$fixed" -eq 1 ] && exit 0

    sleep 0.2
    i=$((i + 1))
done

exit 0
