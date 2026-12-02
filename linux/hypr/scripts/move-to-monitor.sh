#!/usr/bin/env bash
# move-to-monitor.sh — send the active window to the next monitor
#
# Usage:  move-to-monitor.sh
# Bind:   Super+Shift+M (user-config.lua)
#
# The window lands on the workspace currently shown by the target monitor.
# With more than two monitors it cycles through them in `hyprctl monitors` order.
# Focus follows the window.
set -u

ACTIVE=$(hyprctl -j activewindow 2>/dev/null)
ADDR=$(jq -r '.address // empty' <<<"$ACTIVE")
[ -z "$ADDR" ] && exit 0

# Special workspaces (minimized windows) have no meaningful monitor target.
case "$(jq -r '.workspace.name // empty' <<<"$ACTIVE")" in special:*) exit 0 ;; esac

SRC_ID=$(jq -r '.monitor' <<<"$ACTIVE")

# Next monitor after the source one, wrapping around.
TARGET_WS=$(hyprctl -j monitors 2>/dev/null | jq -r --argjson src "$SRC_ID" '
    . as $m
    | (map(.id) | index($src)) as $i
    | if $i == null or length < 2 then empty
      else $m[($i + 1) % length].activeWorkspace.id end')

[ -z "$TARGET_WS" ] && exit 0

hyprctl dispatch "hl.dsp.window.move({ workspace = \"$TARGET_WS\", window = \"address:$ADDR\", follow = true })" >/dev/null 2>&1

exit 0
