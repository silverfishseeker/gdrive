#!/usr/bin/env bash
# Installs (or updates) gdrive. Safe to repeat: it does not touch accounts or tokens.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
MIN_RCLONE="1.76"

[ "$(id -u)" -ne 0 ] || { echo "Do not run this as root or with sudo (it asks for sudo only for apt)."; exit 1; }
command -v python3 >/dev/null || { echo "python3 is missing."; exit 1; }
command -v systemctl >/dev/null || { echo "systemd is missing."; exit 1; }
. /etc/os-release
[ "${ID:-}" = ubuntu ] || echo "Warning: this is meant for Ubuntu (detected: ${ID:-?})."
case "${XDG_CURRENT_DESKTOP:-}" in *GNOME*) ;; *) echo "Warning: this does not look like GNOME (${XDG_CURRENT_DESKTOP:-?}); the tray icon may not show.";; esac

# --- rclone: only checked, never installed here
RC=/usr/local/bin/rclone
MISSING_RCLONE=
if [ -x "$RC" ]; then
    V="$("$RC" version | head -1 | sed 's/^rclone v//')"
    if [ "$(printf '%s\n%s\n' "$MIN_RCLONE" "$V" | sort -V | head -1)" != "$MIN_RCLONE" ]; then
        echo "rclone $V is too old (>= $MIN_RCLONE needed)."; MISSING_RCLONE=1
    fi
else
    echo "There is no rclone at $RC."; MISSING_RCLONE=1
fi
if [ -n "$MISSING_RCLONE" ]; then
    cat <<'MSG'
Install it yourself (the apt package is too old):
  cd "$(mktemp -d)" && curl -LO https://downloads.rclone.org/rclone-current-linux-amd64.zip
  unzip rclone-current-linux-amd64.zip && sudo install -m 755 rclone-*/rclone /usr/local/bin/rclone
and run ./install.sh again
MSG
    exit 1
fi

# --- apt packages (only the missing ones)
PKGS=(gir1.2-ayatanaappindicator3-0.1 fuse3 psmisc)
MISSING=()
for p in "${PKGS[@]}"; do dpkg -s "$p" >/dev/null 2>&1 || MISSING+=("$p"); done
if [ "${#MISSING[@]}" -gt 0 ]; then
    echo "Missing packages: ${MISSING[*]}"
    echo "Running: sudo apt install ${MISSING[*]}"
    sudo apt install -y "${MISSING[@]}"
fi

# --- files
install -d ~/.local/bin ~/.config/systemd/user ~/.local/share/applications ~/.config/autostart \
           ~/.local/share/icons/hicolor/scalable/apps
install -m 644 "$HERE/icons/es.silver.GdriveBandeja.svg" ~/.local/share/icons/hicolor/scalable/apps/
install -m 755 "$HERE/gdrive.py" ~/.local/bin/gdrive
SERVICE_CHANGED=
if ! cmp -s "$HERE/rclone-drive@.service" ~/.config/systemd/user/rclone-drive@.service; then
    SERVICE_CHANGED=1
    install -m 644 "$HERE/rclone-drive@.service" ~/.config/systemd/user/rclone-drive@.service
fi
sed "s|@HOME@|$HOME|" "$HERE/es.silver.GdriveBandeja.desktop" > ~/.local/share/applications/es.silver.GdriveBandeja.desktop
cp ~/.local/share/applications/es.silver.GdriveBandeja.desktop ~/.config/autostart/
systemctl --user daemon-reload

# --- tray icon (restarted so it runs the installed version)
pkill -f "^python3 .*/gdrive bandeja$" 2>/dev/null || true   # leftover from the old Spanish command name
pkill -f "^python3 .*/gdrive tray$" 2>/dev/null || true
sleep 1
if [ -n "${WAYLAND_DISPLAY:-}${DISPLAY:-}" ]; then
    # Clean environment: from a VS Code (snap) terminal, its variables make GTK abort.
    setsid env -u GSETTINGS_SCHEMA_DIR -u GTK_EXE_PREFIX -u GTK_PATH -u GTK_IM_MODULE_FILE -u GTK_MODULES \
        -u LOCPATH -u XDG_DATA_DIRS XDG_DATA_DIRS="${XDG_DATA_DIRS_VSCODE_SNAP_ORIG:-/usr/share/ubuntu:/usr/share/gnome:/usr/local/share/:/usr/share/}" \
        ~/.local/bin/gdrive tray >/dev/null 2>&1 < /dev/null &
    echo "Tray icon (re)started."
fi

echo "Installed."
[ -z "$SERVICE_CHANGED" ] || echo "The service changed: restart each account to apply it (check \"gdrive list\" first): systemctl --user restart rclone-drive@<alias>"
echo "To add an account: gdrive add"
