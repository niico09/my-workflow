# Linux shortcuts

Personal Hyprland keybinds, herdr helper scripts and small shell tools.
`keybinds.lua` started as the CachyOS + Noctalia Hyprland lua base and was
retouched here (clipboard, launcher, translator, Spanish descriptions).
`user-config.lua` is the overlay with Windows-like window management.

`mainMod` is **SUPER**. These configs expect `config/defaults.lua` (terminals,
file manager, etc.) to already exist on the machine; this repo does not ship
monitor layouts (`monitors.conf` / `monitors.lua`) or compiled helpers.

## Install

```bash
linux/install.sh --dry-run    # show the symlinks, write nothing
linux/install.sh              # idempotent symlinks into $HOME
```

The script links:

- `hypr/config/*.lua` and `hypr/scripts/` → `~/.config/hypr/...`
- `herdr-scripts/herdr-*` and `bin/*` → `~/.local/bin`
- `herdr-scripts/herdr-semaforos.service` → `~/.config/systemd/user/`
- `pi/extensions/session-topic.ts` → `~/.pi/agent/extensions/session-topic.ts`

It never touches fish, zsh, `monitors.conf`, `monitors.lua` or `lib/`. If a
destination already exists and is not the intended symlink, it is moved to
`<dest>.bak-my-workflow-<timestamp>`.

Then, by hand:

1. Merge [`herdr/keys.fragment.toml`](herdr/keys.fragment.toml) into
   `~/.config/herdr/config.toml` (prefix is usually `ctrl+a`).
2. Append or source [`shell/bashrc.snippet`](shell/bashrc.snippet) in `~/.bashrc`.
3. Optionally: `systemctl --user daemon-reload && systemctl --user enable --now herdr-semaforos.service`.

Do not copy a live `~/.config/herdr/spaces.json`, `layouts.json`, `flow.json`
or the full `config.toml` — those stay on the machine.

## Hyprland shortcuts (`user-config.lua` + a few from `keybinds.lua`)

| Shortcut | What it does |
| --- | --- |
| `SUPER+D` | Show or hide the desktop |
| `SUPER+M` / `SUPER+ALT+-` | Minimize the active window |
| `SUPER+ALT+=` | Restore minimized windows |
| `SUPER+ALT+arrows` | Aero Snap (half / maximize / restore) |
| `SUPER+SHIFT+Tab` | Task View (workspaces and windows) |
| `SUPER+SHIFT+F` | Toggle maximized / tiled |
| `SUPER+SHIFT+O` | Move the window to the other monitor |
| `SUPER+SHIFT+J` | Force tiling (un-maximize everything on the workspace) |
| `SUPER+Z` | Snap layouts |
| `SUPER+A` | Quick settings |
| `SUPER+P` / `SUPER+SHIFT+P` | Display mode: both / primary / vertical |
| `SUPER+N` / `SHIFT+N` / `ALT+N` | Sticky notes: manager / new note / raise without stealing focus |
| `SUPER+\`` (grave) | Hide or restore the game workspace |
| Right-click on the desktop | Desktop context menu |
| `SUPER+T` | Noctalia translator with the current primary selection |

`display-mode.sh` defaults to connectors `DP-1` and `HDMI-A-2`. Override with
`DISPLAY_MODE_MAIN` and `DISPLAY_MODE_VERT` if yours differ.

`keybinds.lua` also keeps the CachyOS/Noctalia set: `SUPER+Return` terminal,
`SUPER+E` file manager, `SUPER+Q` close, workspaces `SUPER+1..0`, focus and
resize, screenshots, volume/brightness, `SUPER+L` lock, `SUPER+SPACE` launcher,
`SUPER+S` control center, and so on.

## herdr scripts

Symlinked to `~/.local/bin`. Python 3 stdlib only.

| Command | What it does |
| --- | --- |
| `herdr-focus` | Filter the Agents panel to `blocked` and `done` (`on`, `off`, `toggle`, `status`). Bound in the fragment as **Ctrl+A, then Alt+F**. |
| `herdr-layout` | Apply declarative pane layouts from `~/.config/herdr/layouts.json`. |
| `herdr-spaces` | Materialise grouped workspaces from `~/.config/herdr/spaces.json` (dry run by default; `--apply` writes). |
| `herdr-semaforos` | Report git dirty/ahead/behind as workspace tokens. `service install` or the unit in this folder runs it as a systemd user daemon. |

## Pi session-topic extension

`pi/extensions/session-topic.ts` is a Pi extension, linked to
`~/.pi/agent/extensions/session-topic.ts`. It names each interactive Pi session
after its first message and reports the name to herdr, so the `herdr.auto-title`
plugin labels the tab. It never replaces a name set with `/name`, makes one short
call to the session's own model per new chat, and sessions already open need
`/reload`.

Run the tests with `node --test linux/pi/tests/session-topic.test.ts linux/tests/install.test.ts`.

## bin and bash

| Command / alias | What it does |
| --- | --- |
| `check-reboot` | Warn if the loaded NVIDIA module and the installed driver drifted after an update |
| `estado` / `estado-sistema` | Read-only system health check |
| `noctalia-translate-selection` | Used by `SUPER+T` |
| `turno-pc` | One heavy job at a time (flock). Optional priority via `TURNO_PC_PRIO_ALTA` (FIFO if unset) |
