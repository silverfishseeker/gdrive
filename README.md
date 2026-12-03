# gdrive

Google Drive on Ubuntu using `rclone`: each account is mounted at `~/Drive/<alias>` with a cache (like the "streaming" mode of Google Drive for desktop on Windows), plus a tray icon that warns about pending uploads, errors and revoked authorizations.

## ⚠️ Disclaimer

**This project was written entirely by an AI (Claude).** It has been tested only partially (see [Tests](#tests)) and **is not fully reliable**. It mounts remote storage, keeps OAuth tokens in plain text on disk, and can delete local cache and configuration files. Bugs could cause data loss, for example files that were never uploaded.

- **Use it only if you understand what it does.** Read the code and the scripts before running them.
- Keep backups of anything important.
- It is provided **"as is", without warranty of any kind**. The author takes **no responsibility** for any damage, data loss or other consequences of using it. You use it at your own risk.

## Requirements
- Ubuntu with GNOME, `python3` and user-level `systemd`.
- **rclone ≥ 1.76 at `/usr/local/bin/rclone`** (the `apt` package is too old; `install.sh` tells you how to install it).
- Your own Google Cloud app (Drive API enabled, OAuth client of type "Desktop app", published "In production"). `gdrive add` asks for the client ID and secret **only once** and stores them in `~/.config/gdrive-cuentas/cliente.env` (permissions 600).

## Install / update
```bash
./install.sh
```
It can be run repeatedly and does not touch accounts or tokens. It asks for `sudo` only to install missing apt packages.

## Usage
```bash
gdrive add [alias]                    # add the account you choose in the browser
gdrive list                           # accounts, status and pending items
gdrive reconnect alias|email         # re-authorize if Google revoked access
gdrive remove alias|email [--force]   # refuses if something is pending or in use
```
The log is at `~/.local/state/gdrive/gdrive.log`.

## Deleting files
GNOME's Files app "trashes" on a mount by moving files to a hidden `.Trash-<uid>` folder, which for rclone is a real Drive folder. While the tray icon is running, `gdrive` sends what lands there to the **Drive trash** (restore it from drive.google.com) and removes that folder from Drive a few seconds later. These items do not show up in Files' own Trash view. Shift+Delete goes straight to the Drive trash.

## Uninstall
```bash
./uninstall.sh            # refuses if something is pending upload
./uninstall.sh --force    # discards anything pending
```
It asks whether to also delete accounts and data, or keep them for a reinstall. It does not uninstall rclone or apt packages. Revoke access at <https://myaccount.google.com/permissions>.

## Repository files
| File | Installed to |
|---|---|
| `gdrive.py` | `~/.local/bin/gdrive` |
| `rclone-drive@.service` | `~/.config/systemd/user/` |
| `icons/es.silver.GdriveBandeja.svg` | `~/.local/share/icons/hicolor/scalable/apps/` |
| `es.silver.GdriveBandeja.desktop` | `~/.local/share/applications/` and `~/.config/autostart/` |

## Tests
```bash
python3 -m unittest discover -s tests
```
They cover the pure logic only (status, blocking rules, rclone log parsing, `rclone.conf` editing). The FUSE mount, the tray icon, shutdown warnings and the install/uninstall scripts must be tested by hand.

## Secrets
`*.env`, `rclone.conf` and `claves_rclone.txt` are in `.gitignore`. Never commit them.
