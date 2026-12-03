#!/usr/bin/env bash
# Desinstala gdrive. Se niega si hay algo pendiente de subir (salvo --force).
set -uo pipefail
FORCE=
[ "${1:-}" = "--force" ] && FORCE=--force
G=~/.local/bin/gdrive
preguntar() { read -r -p "$1 [s/N] " r; [ "$r" = s ] || [ "$r" = S ]; }

if [ -x "$G" ] && [ -z "$FORCE" ]; then
    if ! "$G" pendientes; then
        echo "No se ha quitado nada. Espera a que termine o usa: ./uninstall.sh --force (se pierde lo pendiente)."
        exit 1
    fi
fi

BORRAR_CUENTAS=
if preguntar "¿Borrar también las cuentas (tokens, caché y carpetas ~/Drive/...)? Si no, se conservan para reinstalar."; then
    BORRAR_CUENTAS=1
fi

CUENTAS=~/.config/gdrive-cuentas/cuentas.txt
if [ -f "$CUENTAS" ] && [ -x "$G" ]; then
    while read -r -u 3 alias _correo; do
        [ -n "$alias" ] || continue
        if [ -n "$BORRAR_CUENTAS" ]; then
            "$G" remove "$alias" $FORCE || { echo "No se pudo quitar '$alias'. Se cancela."; exit 1; }
        else
            systemctl --user disable --now "rclone-drive@$alias.service"
        fi
    done 3< "$CUENTAS"
fi

pkill -f "gdrive bandeja" 2>/dev/null
rm -f ~/.config/systemd/user/rclone-drive@.service \
      ~/.local/share/applications/es.silver.GdriveBandeja.desktop \
      ~/.config/autostart/es.silver.GdriveBandeja.desktop \
      ~/.local/share/icons/hicolor/scalable/apps/es.silver.GdriveBandeja.svg "$G"
systemctl --user daemon-reload

if [ -n "$BORRAR_CUENTAS" ]; then
    if preguntar "¿Borrar también cliente.env (ID y secreto de Google Cloud) y el registro?"; then
        rm -rf ~/.config/gdrive-cuentas ~/.local/state/gdrive
    fi
fi

echo "Desinstalado. No se ha tocado rclone ni los paquetes de apt."
echo "Si ya no usas las cuentas, revoca el acceso en https://myaccount.google.com/permissions (app 'rclone')."
