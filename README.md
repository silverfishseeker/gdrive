# gdrive

Google Drive en Ubuntu con `rclone`: cada cuenta se monta en `~/Drive/<alias>` con caché (como el modo «streaming» de Windows), con un icono en la barra que avisa de subidas pendientes, errores y autorizaciones retiradas.

## Requisitos
- Ubuntu con GNOME, `python3` y `systemd` de usuario.
- **rclone ≥ 1.76 en `/usr/local/bin/rclone`** (el de `apt` es demasiado viejo; `install.sh` te dice cómo instalarlo).
- Una app propia de Google Cloud (Drive API, cliente OAuth «Aplicación de escritorio», publicada «En producción»). `gdrive add` te pide el ID y el secreto **una sola vez** y los guarda en `~/.config/gdrive-cuentas/cliente.env` (permisos 600).

## Instalar / actualizar
```bash
./install.sh
```
Es repetible: no toca cuentas ni tokens. Pide `sudo` solo para instalar paquetes de apt que falten.

## Uso
```bash
gdrive add [alias]                    # añade la cuenta que elijas en el navegador
gdrive list                           # cuentas, estado y pendientes
gdrive reconectar alias|correo        # si Google retira el acceso
gdrive remove alias|correo [--force]  # se niega si hay algo pendiente o en uso
```
El registro está en `~/.local/state/gdrive/gdrive.log`.

## Desinstalar
```bash
./uninstall.sh            # se niega si hay algo pendiente de subir
./uninstall.sh --force    # pierde lo pendiente
```
Pregunta si quieres borrar también cuentas y datos o conservarlos para reinstalar. No desinstala rclone ni paquetes de apt. Revoca el acceso en <https://myaccount.google.com/permissions>.

## Archivos del repositorio
| Archivo | Va a |
|---|---|
| `gdrive.py` | `~/.local/bin/gdrive` |
| `rclone-drive@.service` | `~/.config/systemd/user/` |
| `es.silver.GdriveBandeja.desktop` | `~/.local/share/applications/` y `~/.config/autostart/` |

## Pruebas
```bash
python3 -m unittest discover -s tests
```
Cubren la lógica pura (estado, bloqueos, registro de rclone, edición de `rclone.conf`). El montaje FUSE, el icono y los avisos de apagado hay que probarlos a mano.

## Secretos
`*.env`, `rclone.conf` y `claves_rclone.txt` están en `.gitignore`. Nunca los subas.
