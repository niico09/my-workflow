#!/usr/bin/env bash
# Install my-workflow linux shortcuts via symlinks.
# Does not touch fish/zsh, monitors.conf, monitors.lua, or lib/.
set -euo pipefail

usage() {
  cat <<'H'
Usage: linux/install.sh [--dry-run] [--home DIR]

  --dry-run   Print what would happen; do not write anything.
  --home DIR  Install as if HOME were DIR (default: $HOME). For tests.

Idempotent: a symlink that already points at the intended source is left
alone. Any other existing file or symlink is moved to
<dest>.bak-my-workflow-<timestamp> before the new link is created.

After a real run, this script prints the two manual steps it will not do:
merge linux/herdr/keys.fragment.toml into ~/.config/herdr/config.toml, and
source or append linux/shell/bashrc.snippet in ~/.bashrc.
H
}

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
DRY=0
INSTALL_HOME=${HOME}

while [[ $# -gt 0 ]]; do
  case $1 in
    --dry-run) DRY=1; shift ;;
    --home)
      [[ $# -ge 2 ]] || { echo "install.sh: --home needs a directory" >&2; exit 2; }
      INSTALL_HOME=$2
      shift 2
      ;;
    -h|--help) usage; exit 0 ;;
    *) echo "install.sh: unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

if [[ -d $INSTALL_HOME ]]; then
  INSTALL_HOME=$(cd "$INSTALL_HOME" && pwd)
elif (( DRY )); then
  # Keep the path as given so the dry-run can show destinations.
  INSTALL_HOME=$(readlink -f "$INSTALL_HOME" 2>/dev/null || echo "$INSTALL_HOME")
else
  echo "install.sh: home is not a directory: $INSTALL_HOME" >&2
  exit 2
fi

ts() { date +%Y%m%d-%H%M%S; }

say() { printf '%s\n' "$*"; }

ensure_dir() {
  local d=$1
  if [[ -d $d ]]; then
    return 0
  fi
  if (( DRY )); then
    say "mkdir -p $d"
    return 0
  fi
  mkdir -p "$d"
}

# symlink SRC DEST — never follows DEST if it is already a link
link_one() {
  local src=$1 dest=$2
  local dest_dir
  dest_dir=$(dirname "$dest")

  if [[ ! -e $src ]]; then
    echo "install.sh: missing source: $src" >&2
    exit 1
  fi

  if [[ -L $dest ]]; then
    local current
    current=$(readlink "$dest")
    if [[ $current == "$src" ]]; then
      say "ok  $dest -> $src"
      return 0
    fi
  fi

  if [[ -e $dest || -L $dest ]]; then
    local bak="${dest}.bak-my-workflow-$(ts)"
    if (( DRY )); then
      say "mv  $dest -> $bak"
    else
      mv "$dest" "$bak"
      say "backed up $dest -> $bak"
    fi
  fi

  ensure_dir "$dest_dir"
  if (( DRY )); then
    say "ln -s $src $dest"
  else
    ln -s "$src" "$dest"
    say "ln  $dest -> $src"
  fi
}

# --- Hyprland: only the files this repo ships (never monitors* or lib/) ---
ensure_dir "$INSTALL_HOME/.config/hypr/config"
ensure_dir "$INSTALL_HOME/.config/hypr/scripts"

link_one "$HERE/hypr/config/user-config.lua" "$INSTALL_HOME/.config/hypr/config/user-config.lua"
link_one "$HERE/hypr/config/keybinds.lua" "$INSTALL_HOME/.config/hypr/config/keybinds.lua"

shopt -s nullglob
for src in "$HERE"/hypr/scripts/*; do
  [[ -f $src ]] || continue
  base=$(basename "$src")
  [[ $base == *bak* ]] && continue
  case $base in
    monitors.conf|monitors.lua) echo "install.sh: refusing to install $base" >&2; exit 1 ;;
  esac
  link_one "$src" "$INSTALL_HOME/.config/hypr/scripts/$base"
done
shopt -u nullglob

# --- commands on PATH ---
ensure_dir "$INSTALL_HOME/.local/bin"
for src in "$HERE"/herdr-scripts/herdr-focus \
           "$HERE"/herdr-scripts/herdr-layout \
           "$HERE"/herdr-scripts/herdr-spaces \
           "$HERE"/herdr-scripts/herdr-semaforos \
           "$HERE"/bin/*; do
  [[ -f $src ]] || continue
  [[ $(basename "$src") == *.service ]] && continue
  link_one "$src" "$INSTALL_HOME/.local/bin/$(basename "$src")"
done

# --- systemd user unit (symlink only; enable by hand) ---
ensure_dir "$INSTALL_HOME/.config/systemd/user"
link_one "$HERE/herdr-scripts/herdr-semaforos.service" \
  "$INSTALL_HOME/.config/systemd/user/herdr-semaforos.service"

# --- Pi extension ---
ensure_dir "$INSTALL_HOME/.pi/agent/extensions"
link_one "$HERE/pi/extensions/session-topic.ts" \
  "$INSTALL_HOME/.pi/agent/extensions/session-topic.ts"

cat <<EOM

Manual steps (not done by this script):

1. Herdr key: merge the tables in
     $HERE/herdr/keys.fragment.toml
   into ~/.config/herdr/config.toml (prefix is usually ctrl+a).
   Then, from inside herdr, Ctrl+A then Alt+F runs: herdr-focus toggle

2. Bash aliases: append or source
     $HERE/shell/bashrc.snippet
   in ~/.bashrc (PATH uses \$HOME; fish and zsh are left alone).

3. If you want herdr-semaforos at login:
     systemctl --user daemon-reload
     systemctl --user enable --now herdr-semaforos.service
EOM

if (( DRY )); then
  say ""
  say "(dry-run: nothing was written)"
fi
