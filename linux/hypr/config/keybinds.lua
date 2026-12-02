-- Keybinds (ex keybinds.conf). mainMod y programas viven en config/defaults.lua.
local defaults = require("config/defaults")
local mainMod = defaults.main_mod

-- Básicos
hl.bind(mainMod .. " + RETURN", hl.dsp.exec_cmd(defaults.terminal), { description = "Opens your preferred terminal emulator (" .. defaults.terminal .. ")" })
hl.bind(mainMod .. " + E", hl.dsp.exec_cmd(defaults.filemanager), { description = "Opens your preferred filemanager (" .. defaults.filemanager .. ")" })
hl.bind(mainMod .. " + Q", hl.dsp.window.close(), { description = "Closes (not kill) current window" })
hl.bind(mainMod .. " + SHIFT + M", hl.dsp.exec_cmd([[loginctl terminate-user ""]]), { description = "Exits Hyprland by terminating the user sessions" })
hl.bind(mainMod .. " + V", hl.dsp.exec_cmd("cliphist list | wofi --dmenu | cliphist decode | wl-copy"), { description = "Historial del portapapeles" })
hl.bind(mainMod .. " + F", hl.dsp.window.fullscreen(), { description = "Toggles current window fullscreen mode" })
hl.bind(mainMod .. " + Y", hl.dsp.window.pin(), { description = "Pin current window (shows on all workspaces)" })
hl.bind(mainMod .. " + J", hl.dsp.layout("togglesplit"), { description = "Toggles current window split" })

-- Screenshots
hl.bind("Print", hl.dsp.exec_cmd(defaults.shot_region), { description = "Creates a screenshot of an area" })
hl.bind("CTRL + Print", hl.dsp.exec_cmd(defaults.shot_window), { description = "Creates a screenshot of the active window" })
hl.bind("ALT + Print", hl.dsp.exec_cmd(defaults.shot_screen), { description = "Creates a screenshot of the active display" })

-- Grupos
hl.bind(mainMod .. " + K", hl.dsp.group.toggle(), { description = "Toggles  current window group mode (ungroup all related)" })
hl.bind(mainMod .. " + Tab", hl.dsp.group.next(), { description = "Switches to the next window in the group" })

-- Toggle gaps (antes `hyprctl keyword`; con Lua se usa `hyprctl eval` + hl.config)
hl.bind(mainMod .. " + SHIFT + G", hl.dsp.exec_cmd("hyprctl eval 'hl.config({ general = { gaps_out = 5, gaps_in = 3 } })'"), { description = "Set CachyOS default gaps" })
hl.bind(mainMod .. " + G", hl.dsp.exec_cmd("hyprctl eval 'hl.config({ general = { gaps_out = 0, gaps_in = 0 } })'"), { description = "Remove gaps between window" })

-- Volumen (bindel = locked + repeating)
hl.bind("XF86AudioRaiseVolume", hl.dsp.exec_cmd("noctalia msg volume-up"), { locked = true, repeating = true })
hl.bind("XF86AudioLowerVolume", hl.dsp.exec_cmd("noctalia msg volume-down"), { locked = true, repeating = true })
hl.bind("XF86AudioMute", hl.dsp.exec_cmd("noctalia msg volume-mute"), { locked = true, repeating = true })

-- Reproducción
hl.bind("XF86AudioPlay", hl.dsp.exec_cmd("playerctl play-pause"), { description = "Toggles play/pause" })
hl.bind("XF86AudioNext", hl.dsp.exec_cmd("playerctl next"), { description = "Next track" })
hl.bind("XF86AudioPrev", hl.dsp.exec_cmd("playerctl previous"), { description = "Previous track" })

-- Brillo y bloqueo
hl.bind("XF86MonBrightnessUp", hl.dsp.exec_cmd("noctalia msg brightness-up"), { locked = true, repeating = true })
hl.bind("XF86MonBrightnessDown", hl.dsp.exec_cmd("noctalia msg brightness-down"), { locked = true, repeating = true })
hl.bind(mainMod .. " + L", hl.dsp.exec_cmd("noctalia msg session lock"), { description = "Lock the screen" })

-- Noctalia Shell
hl.bind(mainMod .. " + SPACE", hl.dsp.exec_cmd("noctalia msg panel-toggle launcher"), { description = "Noctalia: abre el launcher" })
hl.bind(mainMod .. " + T", hl.dsp.exec_cmd("~/.local/bin/noctalia-translate-selection"), { description = "Noctalia: open translator with selected text" })
hl.bind(mainMod .. " + S", hl.dsp.exec_cmd("noctalia msg panel-toggle control-center"), { description = "Noctalia: abre el control center" })
hl.bind(mainMod .. " + SHIFT + S", hl.dsp.exec_cmd("noctalia msg settings-toggle"), { description = "Noctalia: abre la configuracion" })
hl.bind("ALT + Tab", hl.dsp.exec_cmd("noctalia msg window-switcher hold"), { description = "Noctalia: window switcher" })

-- Quirk del .conf: bind normal de SUPER+LMB con `movewindow` sin argumentos
-- (no hacía nada; el drag real es el bindm de más abajo). Se preserva igual.
hl.bind(mainMod .. " + mouse:272", hl.dsp.no_op(), { description = "Move the window towards a direction" })

-- Mover ventana con SUPER SHIFT + flechas
hl.bind(mainMod .. " + SHIFT + left", hl.dsp.window.move({ direction = "left" }), { description = "Move active window to the left" })
hl.bind(mainMod .. " + SHIFT + right", hl.dsp.window.move({ direction = "right" }), { description = "Move active window to the right" })
hl.bind(mainMod .. " + SHIFT + up", hl.dsp.window.move({ direction = "up" }), { description = "Move active window upwards" })
hl.bind(mainMod .. " + SHIFT + down", hl.dsp.window.move({ direction = "down" }), { description = "Move active window downwards" })

-- Mover foco con flechas
hl.bind(mainMod .. " + left", hl.dsp.focus({ direction = "left" }), { description = "Move focus to the left" })
hl.bind(mainMod .. " + right", hl.dsp.focus({ direction = "right" }), { description = "Move focus to the right" })
hl.bind(mainMod .. " + up", hl.dsp.focus({ direction = "up" }), { description = "Move focus upwards" })
hl.bind(mainMod .. " + down", hl.dsp.focus({ direction = "down" }), { description = "Move focus downwards" })

-- Submap: modo resize
hl.bind(mainMod .. " + R", hl.dsp.submap("resize"), { description = "Activates window resizing mode" })
hl.define_submap("resize", function()
    hl.bind("right", hl.dsp.window.resize({ x = 15, y = 0, relative = true }), { description = "Resize to the right (resizing mode)" })
    hl.bind("left", hl.dsp.window.resize({ x = -15, y = 0, relative = true }), { description = "Resize to the left (resizing mode)" })
    hl.bind("up", hl.dsp.window.resize({ x = 0, y = -15, relative = true }), { description = "Resize upwards (resizing mode)" })
    hl.bind("down", hl.dsp.window.resize({ x = 0, y = 15, relative = true }), { description = "Resize downwards (resizing mode)" })
    hl.bind("l", hl.dsp.window.resize({ x = 15, y = 0, relative = true }), { description = "Resize to the right (resizing mode)" })
    hl.bind("h", hl.dsp.window.resize({ x = -15, y = 0, relative = true }), { description = "Resize to the left (resizing mode)" })
    hl.bind("k", hl.dsp.window.resize({ x = 0, y = -15, relative = true }), { description = "Resize upwards (resizing mode)" })
    hl.bind("j", hl.dsp.window.resize({ x = 0, y = 15, relative = true }), { description = "Resize downwards (resizing mode)" })
    hl.bind("escape", hl.dsp.submap("reset"), { description = "Ends window resizing mode" })
end)

-- Resize rápido con teclado (SUPER CTRL SHIFT)
hl.bind(mainMod .. " + CTRL + SHIFT + right", hl.dsp.window.resize({ x = 15, y = 0, relative = true }), { description = "Resize to the right" })
hl.bind(mainMod .. " + CTRL + SHIFT + left", hl.dsp.window.resize({ x = -15, y = 0, relative = true }), { description = "Resize to the left" })
hl.bind(mainMod .. " + CTRL + SHIFT + up", hl.dsp.window.resize({ x = 0, y = -15, relative = true }), { description = "Resize upwards" })
hl.bind(mainMod .. " + CTRL + SHIFT + down", hl.dsp.window.resize({ x = 0, y = 15, relative = true }), { description = "Resize downwards" })
hl.bind(mainMod .. " + CTRL + SHIFT + l", hl.dsp.window.resize({ x = 15, y = 0, relative = true }), { description = "Resize to the right" })
hl.bind(mainMod .. " + CTRL + SHIFT + h", hl.dsp.window.resize({ x = -15, y = 0, relative = true }), { description = "Resize to the left" })
hl.bind(mainMod .. " + CTRL + SHIFT + k", hl.dsp.window.resize({ x = 0, y = -15, relative = true }), { description = "Resize upwards" })
hl.bind(mainMod .. " + CTRL + SHIFT + j", hl.dsp.window.resize({ x = 0, y = 15, relative = true }), { description = "Resize downwards" })

-- Resize / mover con el mouse (bindm)
hl.bind(mainMod .. " + mouse:273", hl.dsp.window.resize(), { mouse = true })
hl.bind(mainMod .. " + mouse:272", hl.dsp.window.drag(), { mouse = true })

-- Mover ventana a un workspace (SUPER CTRL [1-0])
for i = 1, 10 do
    local key = i % 10
    hl.bind(mainMod .. " + CTRL + " .. key, hl.dsp.window.move({ workspace = i }), { description = "Move window and switch to workspace " .. i })
end
hl.bind(mainMod .. " + CTRL + left", hl.dsp.window.move({ workspace = "-1" }), { description = "Move window and switch to the next workspace" })
hl.bind(mainMod .. " + CTRL + right", hl.dsp.window.move({ workspace = "+1" }), { description = "Move window and switch to the previous workspace" })

-- Mover ventana en silencio (SUPER SHIFT [1-0])
for i = 1, 10 do
    local key = i % 10
    hl.bind(mainMod .. " + SHIFT + " .. key, hl.dsp.window.move({ workspace = i, follow = false }), { description = "Move window silently to workspace " .. i })
end

-- Cambiar de workspace (SUPER [1-0])
for i = 1, 10 do
    local key = i % 10
    hl.bind(mainMod .. " + " .. key, hl.dsp.focus({ workspace = i }), { description = "Switch to workspace " .. i })
end
hl.bind(mainMod .. " + PERIOD", hl.dsp.focus({ workspace = "e+1" }), { description = "Scroll through workspaces incrementally" })
hl.bind(mainMod .. " + COMMA", hl.dsp.focus({ workspace = "e-1" }), { description = "Scroll through workspaces decrementally" })
hl.bind(mainMod .. " + mouse_down", hl.dsp.focus({ workspace = "e+1" }), { description = "Scroll through workspaces incrementally" })
hl.bind(mainMod .. " + mouse_up", hl.dsp.focus({ workspace = "e-1" }), { description = "Scroll through workspaces decrementally" })
hl.bind(mainMod .. " + slash", hl.dsp.focus({ workspace = "previous" }), { description = "Switch to the previous workspace" })

-- Workspaces especiales (scratchpads)
hl.bind(mainMod .. " + minus", hl.dsp.window.move({ workspace = "special" }), { description = "Move active window to Special workspace" })
hl.bind(mainMod .. " + equal", hl.dsp.workspace.toggle_special("special"), { description = "Toggles the Special workspace" })
hl.bind(mainMod .. " + F1", hl.dsp.workspace.toggle_special("scratchpad"), { description = "Call special workspace scratchpad" })
hl.bind(mainMod .. " + ALT + SHIFT + F1", hl.dsp.window.move({ workspace = "special:scratchpad", follow = false }), { description = "Move active window to special workspace scratchpad" })

-- Opciones de binds (ex bloque `binds {}`)
hl.config({
    binds = {
        allow_workspace_cycles = true,
        workspace_back_and_forth = true,
        workspace_center_on = true,
        movefocus_cycles_fullscreen = true,
        window_direction_monitor_fallback = true,
    },
})
