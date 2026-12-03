#!/usr/bin/env bash
# Instala (o actualiza) gdrive. Se puede repetir sin romper cuentas ni tokens.
set -euo pipefail
AQUI="$(cd "$(dirname "$0")" && pwd)"
MIN_RCLONE="1.76"

[ "$(id -u)" -ne 0 ] || { echo "No lo ejecutes como root ni con sudo (pedirá sudo solo para apt)."; exit 1; }
command -v python3 >/dev/null || { echo "Falta python3."; exit 1; }
command -v systemctl >/dev/null || { echo "Falta systemd."; exit 1; }
. /etc/os-release
[ "${ID:-}" = ubuntu ] || echo "Aviso: esto está pensado para Ubuntu (detectado: ${ID:-?})."
case "${XDG_CURRENT_DESKTOP:-}" in *GNOME*) ;; *) echo "Aviso: no parece GNOME (${XDG_CURRENT_DESKTOP:-?}); el icono puede no verse.";; esac

# --- rclone: solo se comprueba, no se instala
RC=/usr/local/bin/rclone
if [ -x "$RC" ]; then
    V="$("$RC" version | head -1 | sed 's/^rclone v//')"
    if [ "$(printf '%s\n%s\n' "$MIN_RCLONE" "$V" | sort -V | head -1)" != "$MIN_RCLONE" ]; then
        echo "rclone $V es demasiado viejo (hace falta >= $MIN_RCLONE)."; FALTA_RCLONE=1
    fi
else
    echo "No hay rclone en $RC."; FALTA_RCLONE=1
fi
if [ -n "${FALTA_RCLONE:-}" ]; then
    cat <<'MSG'
Instálalo tú (el paquete de apt es demasiado viejo):
  cd "$(mktemp -d)" && curl -LO https://downloads.rclone.org/rclone-current-linux-amd64.zip
  unzip rclone-current-linux-amd64.zip && sudo install -m 755 rclone-*/rclone /usr/local/bin/rclone
y vuelve a ejecutar ./install.sh
MSG
    exit 1
fi

# --- paquetes de apt (solo los que faltan)
PAQ=(gir1.2-ayatanaappindicator3-0.1 libnotify-bin fuse3 psmisc)
FALTAN=()
for p in "${PAQ[@]}"; do dpkg -s "$p" >/dev/null 2>&1 || FALTAN+=("$p"); done
if [ "${#FALTAN[@]}" -gt 0 ]; then
    echo "Faltan paquetes: ${FALTAN[*]}"
    echo "Se ejecutará: sudo apt install ${FALTAN[*]}"
    sudo apt install -y "${FALTAN[@]}"
fi

# --- archivos
install -d ~/.local/share/icons/hicolor/scalable/apps
install -m 644 "$AQUI/icons/es.silver.GdriveBandeja.svg" ~/.local/share/icons/hicolor/scalable/apps/
install -d ~/.local/bin ~/.config/systemd/user ~/.local/share/applications ~/.config/autostart
install -m 755 "$AQUI/gdrive.py" ~/.local/bin/gdrive
CAMBIO_SERVICIO=
if ! cmp -s "$AQUI/rclone-drive@.service" ~/.config/systemd/user/rclone-drive@.service; then
    CAMBIO_SERVICIO=1
    install -m 644 "$AQUI/rclone-drive@.service" ~/.config/systemd/user/rclone-drive@.service
fi
sed "s|@HOME@|$HOME|" "$AQUI/es.silver.GdriveBandeja.desktop" > ~/.local/share/applications/es.silver.GdriveBandeja.desktop
cp ~/.local/share/applications/es.silver.GdriveBandeja.desktop ~/.config/autostart/
systemctl --user daemon-reload

# --- icono
if pgrep -f "gdrive bandeja" >/dev/null; then
    echo "El icono ya está en marcha; se verá la versión nueva al reiniciarlo (o al volver a iniciar sesión)."
elif [ -n "${WAYLAND_DISPLAY:-}${DISPLAY:-}" ]; then
    # Entorno limpio: si se ejecuta desde una terminal de VS Code (snap), sus variables hacen abortar a GTK.
    setsid env -u GSETTINGS_SCHEMA_DIR -u GTK_EXE_PREFIX -u GTK_PATH -u GTK_IM_MODULE_FILE -u GTK_MODULES \
        -u LOCPATH -u XDG_DATA_DIRS XDG_DATA_DIRS="${XDG_DATA_DIRS_VSCODE_SNAP_ORIG:-/usr/share/ubuntu:/usr/share/gnome:/usr/local/share/:/usr/share/}" \
        ~/.local/bin/gdrive bandeja >/dev/null 2>&1 < /dev/null &
    echo "Icono arrancado."
fi

echo "Instalado."
[ -z "$CAMBIO_SERVICIO" ] || echo "El servicio ha cambiado: las cuentas ya montadas lo usarán al reiniciar su servicio o al cerrar sesión y volver a entrar."
echo "Para añadir una cuenta: gdrive add"
