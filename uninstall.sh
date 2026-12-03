#!/usr/bin/env bash
# Uninstalls gdrive. Refuses if anything is pending upload (unless --force).
set -uo pipefail
FORCE=
[ "${1:-}" = "--force" ] && FORCE=--force
G=~/.local/bin/gdrive
ask() { read -r -p "$1 [y/N] " r; [ "$r" = y ] || [ "$r" = Y ]; }

if [ -x "$G" ] && [ -z "$FORCE" ]; then
    if ! "$G" pending; then
        echo "Nothing was removed. Wait for it to finish or use: ./uninstall.sh --force (pending items are lost)."
        exit 1
    fi
fi

DELETE_ACCOUNTS=
if ask "Also delete the accounts (tokens, cache and ~/Drive/... folders)? If not, they are kept for a reinstall."; then
    DELETE_ACCOUNTS=1
fi

ACCOUNTS=~/.config/gdrive-cuentas/cuentas.txt
if [ -f "$ACCOUNTS" ] && [ -x "$G" ]; then
    while read -r -u 3 alias _email; do
        [ -n "$alias" ] || continue
        if [ -n "$DELETE_ACCOUNTS" ]; then
            "$G" remove "$alias" $FORCE || { echo "Could not remove '$alias'. Cancelled."; exit 1; }
        else
            systemctl --user disable --now "rclone-drive@$alias.service"
        fi
    done 3< "$ACCOUNTS"
fi

pkill -f "^python3 .*/gdrive tray$" 2>/dev/null
rm -f ~/.config/systemd/user/rclone-drive@.service \
      ~/.local/share/applications/es.silver.GdriveBandeja.desktop \
      ~/.config/autostart/es.silver.GdriveBandeja.desktop \
      ~/.local/share/icons/hicolor/scalable/apps/es.silver.GdriveBandeja.svg "$G"
systemctl --user daemon-reload

if [ -n "$DELETE_ACCOUNTS" ]; then
    if ask "Also delete cliente.env (Google Cloud ID and secret) and the log?"; then
        rm -rf ~/.config/gdrive-cuentas ~/.local/state/gdrive
    fi
fi

echo "Uninstalled. rclone and the apt packages were not touched."
echo "If you no longer use the accounts, revoke access at https://myaccount.google.com/permissions (app 'rclone')."
