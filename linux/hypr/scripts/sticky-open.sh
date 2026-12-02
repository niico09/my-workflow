#!/usr/bin/env bash
# sticky-open.sh — abre (o trae al frente) la app sticky, y neutraliza su ventana ancla.
#
# POR QUÉ NO ALCANZA CON `sticky`
# Un `sticky` pelado sobre una instancia ya corriendo es un NO-OP silencioso:
# sticky.py, do_command_line() hace `if not self.has_activated: self.activate()`, y en una
# instancia viva `has_activated` ya es True. Resultado: apretás la tecla y no pasa nada.
#
# LA FORMA CONFIABLE (dos caminos, según el estado)
#  1. Si la app YA corre: activarla por D-Bus (org.freedesktop.Application.Activate en
#     /org/x/sticky) -> do_activate() -> open_manager().
#  2. Si NO corre: lanzarla directamente. No alcanza con confiar en la activación D-Bus,
#     porque el bus de sesión lee /usr/share/dbus-1/services al ARRANCAR: si el paquete se
#     instaló con la sesión ya iniciada, el bus todavía no conoce org.x.sticky y la
#     activación falla (verificado: falla en silencio, "name not activatable"). Recién
#     después del próximo relogin el camino D-Bus queda disponible.
#
# Después achica el ancla que Hyprland agranda a 800x800 (ver sticky-anchor.sh).
set -u

if busctl --user status org.x.sticky >/dev/null 2>&1; then
    # Ya corre: activar abre el manager (y si la instancia quedó en estado zombi, la revive).
    # OJO: Activate lleva un a{sv} OBLIGATORIO (platform_data). Sin el argumento, gdbus falla
    # con InvalidArgs y, con la salida silenciada, el atajo no hace NADA (bug 2026-10-14).
    gdbus call --session \
        --dest org.x.sticky \
        --object-path /org/x/sticky \
        --method org.freedesktop.Application.Activate '{}' >/dev/null 2>&1
else
    # No corre: lanzarla. El manager se abre solo (gsettings show-manager = true).
    setsid nohup /usr/bin/sticky >/dev/null 2>&1 < /dev/null &
fi

exec "$(dirname "$0")/sticky-anchor.sh"
