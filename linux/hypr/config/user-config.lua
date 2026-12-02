-- USER CONFIG (ex user-config.conf). Se carga último y sobrescribe los demás módulos.
local defaults = require("config/defaults")
local mainMod = defaults.main_mod

-- 1. Paleta propia — neutros fríos + un solo acento apagado.
local pal = {
    cachydblue  = "rgba(0f1115ff)",
    cachymblue  = "rgba(23272fff)",
    cachylblue  = "rgba(5a626fff)",
    cachylgreen = "rgba(7fa8a3ff)",
    cachymgreen = "rgba(4f6b68ff)",
    cachydgreen = "rgba(2e3a39ff)",
    cachywhite  = "rgba(d7dbe2ff)",
    cachygrey   = "rgba(858d9bff)",
    cachygray   = "rgba(4a515dff)",
}

-- 2. Geometría — bordes finos y aire.
hl.config({
    general = {
        gaps_in = 5,
        gaps_out = 12,
        border_size = 2,
        resize_on_border = true,
        col = {
            active_border = pal.cachylgreen,
            inactive_border = pal.cachymblue,
        },
    },
})

-- 3. Decoración — sin blur ni sombras.
hl.config({
    decoration = {
        rounding = 8,
        active_opacity = 1.0,
        inactive_opacity = 0.97,

        blur = {
            enabled = false,
            size = 15,
            passes = 2,
            xray = true,
        },

        shadow = {
            enabled = false,
        },
    },
})

-- 4. Animaciones — discretas y rápidas (reemplazan al "overshot").
hl.curve("ease", { type = "bezier", points = { {0.25, 0.1}, {0.25, 1.0} } })
hl.config({ animations = { enabled = true } })
hl.animation({ leaf = "windowsIn", enabled = true, speed = 3, bezier = "ease", style = "slide" })
hl.animation({ leaf = "windowsOut", enabled = true, speed = 3, bezier = "ease", style = "popin 90%" })
hl.animation({ leaf = "workspacesIn", enabled = true, speed = 4, bezier = "ease", style = "slide" })
hl.animation({ leaf = "workspacesOut", enabled = true, speed = 4, bezier = "ease", style = "slidefade 70%" })
hl.animation({ leaf = "border", enabled = true, speed = 6, bezier = "default" })
hl.animation({ leaf = "fade", enabled = true, speed = 4, bezier = "default" })

-- 5. Override de workspace rules (mismos selectores que windowrules.lua).
hl.workspace_rule({ workspace = "w[tv1-10]", gaps_out = 12, gaps_in = 5 })
hl.workspace_rule({ workspace = "f[1]", gaps_out = 12, gaps_in = 5 })

-- 5b. Reglas `windowrule2` (inertes en el .conf): ver nota en windowrules.lua.
if defaults.legacy_window_rules then
    hl.window_rule({ match = { float = false, workspace = "f[1-10]" }, border_size = 2 })
    hl.window_rule({ match = { float = false, workspace = "f[1-10]" }, rounding = 8 })
    hl.window_rule({ match = { float = true, workspace = "w[fv1-10]" }, border_size = 2 })
    hl.window_rule({ match = { float = true, workspace = "w[fv1-10]" }, rounding = 8 })
    hl.window_rule({ match = { float = true, workspace = "w[fv1-10]" }, border_color = pal.cachylblue })
end

-- 6. Menú contextual del escritorio (bindn = no consumitivo).
hl.bind("mouse:273", hl.dsp.exec_cmd("~/.config/hypr/scripts/desktop-menu.sh"), { non_consuming = true })

-- 7. Mostrar / ocultar el escritorio.
hl.bind(mainMod .. " + D", hl.dsp.exec_cmd("~/.config/hypr/scripts/show-desktop.sh toggle"), { description = "Mostrar u ocultar el escritorio" })

-- 8. Minimizar / restaurar ventana.
hl.bind(mainMod .. " + ALT + minus", hl.dsp.exec_cmd("~/.config/hypr/scripts/minimize-window.sh min"), { description = "Minimizar la ventana activa" })
hl.bind(mainMod .. " + ALT + equal", hl.dsp.exec_cmd("~/.config/hypr/scripts/minimize-window.sh restore"), { description = "Restaurar ventanas minimizadas" })

-- 9. Aero Snap (Super+Alt + flechas) y comportamientos estilo Windows.
hl.bind(mainMod .. " + ALT + left", hl.dsp.exec_cmd("~/.config/hypr/scripts/snap.sh l"), { description = "Aero Snap: mitad izquierda" })
hl.bind(mainMod .. " + ALT + right", hl.dsp.exec_cmd("~/.config/hypr/scripts/snap.sh r"), { description = "Aero Snap: mitad derecha" })
hl.bind(mainMod .. " + ALT + up", hl.dsp.exec_cmd("~/.config/hypr/scripts/snap.sh max"), { description = "Aero Snap: maximizar o restaurar" })
hl.bind(mainMod .. " + ALT + down", hl.dsp.exec_cmd("~/.config/hypr/scripts/snap.sh min"), { description = "Aero Snap: restaurar o minimizar" })

hl.bind(mainMod .. " + M", hl.dsp.exec_cmd("~/.config/hypr/scripts/minimize-window.sh min"), { description = "Minimizar la ventana activa" })

hl.bind(mainMod .. " + SHIFT + Tab", hl.dsp.exec_cmd("~/.config/hypr/scripts/taskview.sh"), { description = "Task View: espacios y ventanas" })

hl.bind(mainMod .. " + SHIFT + F", hl.dsp.window.fullscreen({ mode = "maximized" }), { description = "Alternar maximizado / mosaico (ventanas lado a lado)" })
hl.bind(mainMod .. " + SHIFT + O", hl.dsp.exec_cmd("~/.config/hypr/scripts/move-to-monitor.sh"), { description = "Move active window to the other monitor" })
hl.bind(mainMod .. " + SHIFT + J",hl.dsp.exec_cmd("~/.config/hypr/scripts/force-split.sh"), { description = "Forzar mosaico: des-maximiza todas las ventanas del workspace" })

hl.bind(mainMod .. " + Z", hl.dsp.exec_cmd("~/.config/hypr/scripts/snaplayouts.sh"), { description = "Distribuir ventana (snap layouts)" })
hl.bind(mainMod .. " + A", hl.dsp.exec_cmd("~/.config/hypr/scripts/quicksettings.sh"), { description = "Ajustes rapidos" })

-- 10. Modo de pantalla (estilo Win+P): ambas -> solo principal -> solo vertical.
hl.bind(mainMod .. " + P", hl.dsp.exec_cmd("~/.config/hypr/scripts/display-mode.sh cycle"), { description = "Modo de pantalla: ambas / principal / vertical" })
hl.bind(mainMod .. " + SHIFT + P", hl.dsp.exec_cmd("~/.config/hypr/scripts/display-mode.sh hdmi"), { description = "Solo la pantalla vertical (libera la principal)" })

-- 11. Sticky notes (post-its).
-- `float = true` es obligatorio: sin él, la regla global `{ float = false } -> maximize`
-- (sección 5b) abriría cada post-it maximizado. `pin` acá significa "visible en TODAS las
-- workspaces" (solo floating), NO "siempre arriba": Hyprland no tiene always-on-top para
-- toplevels, así que el `set_keep_above()` de la app queda inerte. Sin reglas `move`/`size`:
-- la app persiste su propia geometría (`configure-event`) y pelearíamos con ella.
local sticky_class = "^(Sticky\\.py|sticky|Sticky)$" -- res_class real = "Sticky.py" (deriva del ejecutable, no del prgname)
hl.window_rule({ match = { class = sticky_class }, float = true })
hl.window_rule({ match = { class = sticky_class }, pin = true })
-- OJO: `sticky` pelado NO hace nada sobre una instancia ya corriendo (do_command_line:
-- `if not self.has_activated: self.activate()`). La forma confiable de abrir el manager es
-- activar la aplicación por D-Bus (org.freedesktop.Application.Activate en /org/x/sticky);
-- el helper además achica la ventana ancla que Hyprland agranda a 800x800 (ver scripts/).
hl.bind(mainMod .. " + N", hl.dsp.exec_cmd("~/.config/hypr/scripts/sticky-open.sh"), { description = "Sticky notes: abrir el manager (o lanzar la app)" })
hl.bind(mainMod .. " + SHIFT + N", hl.dsp.exec_cmd(defaults.notes .. " --new"), { description = "Sticky notes: nueva nota" })
-- Z-order manual: lo más parecido a "siempre arriba" que Hyprland permite. `alter_zorder`
-- mueve la ventana al tope del z-order SIN robar el foco (WindowState::moveToZ), así que el
-- post-it se ve por encima de lo que estés usando. El selector `class:` matchea con
-- RE2::FullMatch (ViewQuery.cpp), de ahí los anclajes ^...$. Efecto lateral: la ventana subida
-- queda habilitada para dibujarse sobre fullscreen (m_allowedOverFullscreen = true).
hl.bind(mainMod .. " + ALT + N", hl.dsp.window.alter_zorder({ mode = "top", window = "class:" .. sticky_class }), { description = "Sticky notes: subir los post-its al frente (sin robar el foco)" })

-- 12. Workspace del juego: esconder / recuperar sin overlay.
-- Va en `grave` porque `Super+G` y `Super+Shift+G` ya son el toggle de gaps
-- (keybinds.lua). No usa special:minimized a propósito: el overlay hace que
-- Proton vuelva a reclamar fullscreen + foco y el traspaso de scanout colgaba
-- el compositor (ver scripts/game-workspace.sh y render.direct_scanout).
hl.bind(mainMod .. " + grave", hl.dsp.exec_cmd("~/.config/hypr/scripts/game-workspace.sh toggle"), { description = "Juego: esconder o recuperar su workspace" })
