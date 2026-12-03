# gdrive

Google Drive on Ubuntu using `rclone`: each account is mounted at `~/Drive/<alias>` with a cache (like the "streaming" mode of Google Drive for desktop on Windows), plus a tray icon that warns about pending uploads, errors and revoked authorizations.

## ⚠️ Disclaimer

**This project was written entirely by an AI (Claude).** It has been tested only partially (see [Tests](#tests)) and **is not fully reliable**. It mounts remote storage, keeps OAuth tokens in plain text on disk, and can delete local cache and configuration files. Bugs could cause data loss, for example files that were never uploaded.

- **Use it only if you understand what it does.** Read the code and the scripts before running them.
- Keep backups of anything important.
- It is provided **"as is", without warranty of any kind**. The author takes **no responsibility** for any damage, data loss or other consequences of using it. You use it at your own risk.

Released under the [MIT License](LICENSE).

## Requirements
- Ubuntu with GNOME, `python3` and user-level `systemd`.
- **rclone ≥ 1.76 at `/usr/local/bin/rclone`** (the `apt` package is too old; `install.sh` tells you how to install it).
- **Your own Google Cloud app** (see [below](#your-own-google-cloud-app)). `gdrive add` asks for its client ID and secret **only once** and stores them in `~/.config/gdrive-cuentas/cliente.env` (permissions 600).

## Your own Google Cloud app
Google requires every program that reads a Drive to authenticate through an OAuth app. **Create your own; do not reuse anyone else's** (not the author's, not rclone's shared one, which is being retired). That app, its client ID and its secret identify *you* to Google and carry your quota, so they must never be shared or committed to a repository.

1. In the [Google Cloud console](https://console.cloud.google.com/), create a project and enable the **Google Drive API**.
2. Under *Google Auth Platform*, set up the consent screen as **External** and give the app **your own name**. Do not call it "rclone" or reuse a name that is not yours. Google asks for a home page and a privacy policy URL to publish it; any page of yours will do.
3. Under *Data access*, add the scope `https://www.googleapis.com/auth/drive`.
4. Set the publishing status to **In production**. In "Testing" mode the tokens expire after a week.
5. Create an **OAuth client of type "Desktop app"** and copy its client ID and secret. `gdrive add` will ask for them the first time.

You will see "Google hasn't verified this app" when authorizing. That is expected for a personal app (verification is only needed beyond 100 users): *Advanced > Go to (your app name)*. Organization accounts (work or university) may block external apps.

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
Everything is plain `unittest`, so VS Code's Testing panel finds and runs it (install the recommended **Python** extension; the settings are in `.vscode/`).

| What | Command | Time |
|---|---|---|
| Fast tests, no Docker (pure logic, plus a privacy guard for the public repo) | `GDRIVE_NO_DOCKER=1 python3 -m unittest discover -s tests -t . -v` | seconds |
| Integration tests in a disposable Docker container | `python3 -m unittest discover -s tests -t . -p test_integration.py -v` | ~10 min |
| Everything | `python3 -m unittest discover -s tests -t . -v` | ~10 min |

In VS Code: open the Testing panel and press "Run Tests", or use **Terminal > Run Test Task** (tasks "Tests: all", "Tests: fast (no Docker)" and "Tests: integration (Docker)"). Each integration scenario starts from a clean state, so you can run any of them alone.

### The disposable test environment
`tests/dockerenv.py` builds `tests/docker/Dockerfile` (Ubuntu 26.04 with systemd and a user session, rclone downloaded from rclone.org), starts a container, copies the repo into it and removes the container at the end. The scenarios run `install.sh`, `gdrive` and `uninstall.sh` against **fake clouds** (a local WebDAV server and a plain folder), so no Google account is needed. They cover install/reinstall, network loss, `remove`, uninstall/reinstall and the trash handling, including killing the tray icon half-way.

Needs Docker and your user in the `docker` group. The container is `--privileged` (systemd, FUSE and cutting the network need it), so use it only for this. `GDRIVE_NO_DOCKER=1` skips the integration tests, and they skip themselves if Docker is not usable. It cannot test the Google-specific parts, the real GNOME shutdown dialog or the tray icon being visible. Leftover `gdrive-test-*` containers (e.g. after stopping a run) are removed on the next run.

## Secrets
`*.env`, `rclone.conf` and `claves_rclone.txt` are in `.gitignore`. Never commit them.
