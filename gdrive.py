#!/usr/bin/env python3
"""gdrive: Google Drive accounts mounted with rclone (commands + tray icon).

Usage:
  gdrive add [alias]                     add the account you pick in the browser (or reactivate a registered one)
  gdrive remove alias|email [--force]    remove the account; refuses if anything is pending
  gdrive list                            accounts, status and pending items
  gdrive reconnect alias|email           authorize an account again (if Google invalidated access)
  gdrive tray                            tray icon (started at login)
  gdrive pending                         exit code 1 if any account has pending items (used by uninstall.sh)

Each account = one rclone remote + the folder ~/Drive/<alias> + the service rclone-drive@<alias>.
Event log: ~/.local/state/gdrive/gdrive.log
The client ID and secret live ONLY in ~/.config/gdrive-cuentas/cliente.env
(rclone.conf holds just each account's tokens).
"""
import getpass
import http.client
import json
import logging
import logging.handlers
import os
import posixpath
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

RCLONE = os.environ.get("GDRIVE_RCLONE", "/usr/local/bin/rclone")
HOME = os.path.expanduser("~")
BASE = os.path.join(HOME, "Drive")
CFG_DIR = os.path.join(HOME, ".config/gdrive-cuentas")
CLIENTE = os.path.join(CFG_DIR, "cliente.env")
CUENTAS = os.path.join(CFG_DIR, "cuentas.txt")
UNIT = os.path.join(HOME, ".config/systemd/user/rclone-drive@.service")
CACHE = os.path.join(HOME, ".cache/rclone")
RCLONE_CONF = os.environ.get("RCLONE_CONFIG", os.path.join(HOME, ".config/rclone/rclone.conf"))
VAR_ID, VAR_SECRETO = "RCLONE_DRIVE_CLIENT_ID", "RCLONE_DRIVE_CLIENT_SECRET"
RUN = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
APP_ID = "es.silver.GdriveBandeja"
LOG = os.path.join(HOME, ".local/state/gdrive/gdrive.log")
log = logging.getLogger("gdrive")


def iniciar_registro(origen):
    """Log to a file (rotates at 1 MB, keeps 3 old ones). Secrets are never written."""
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    h = logging.handlers.RotatingFileHandler(LOG, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    h.setFormatter(logging.Formatter(f"%(asctime)s %(levelname)-7s [{origen}] %(message)s",
                                     "%Y-%m-%d %H:%M:%S"))
    log.addHandler(h)
    log.setLevel(logging.INFO)

    def sin_capturar(tipo, valor, traza):
        log.critical("Unhandled error", exc_info=(tipo, valor, traza))
        sys.__excepthook__(tipo, valor, traza)

    sys.excepthook = sin_capturar
    threading.excepthook = lambda a: log.critical(
        "Unhandled error in thread %s", a.thread.name if a.thread else "?",
        exc_info=(a.exc_type, a.exc_value, a.exc_traceback))


class Fallo(Exception):
    pass


# ============================================================ utilities
def sh(*cmd, entrada=None, salida=True):
    return subprocess.run(list(cmd), input=entrada, text=True,
                          stdout=subprocess.PIPE if salida else None,
                          stderr=subprocess.PIPE if salida else None)


def systemctl(*args):
    return sh("systemctl", "--user", *args)


def servicio(alias):
    return f"rclone-drive@{alias}.service"


def servicio_activo(alias):
    return systemctl("is-active", "--quiet", servicio(alias)).returncode == 0


def ruta_cuenta(alias):
    return os.path.join(BASE, alias)


def remotos():
    r = sh(RCLONE, "listremotes")
    return {l.strip().rstrip(":") for l in r.stdout.splitlines() if l.strip()}


def leer_cuentas():
    cuentas = []
    try:
        with open(CUENTAS, encoding="utf-8") as f:
            for linea in f:
                p = linea.split()
                if len(p) >= 2:
                    cuentas.append((p[0], p[1]))
    except FileNotFoundError:
        pass
    return cuentas


def guardar_cuentas(cuentas):
    os.makedirs(CFG_DIR, exist_ok=True)
    with open(CUENTAS, "w", encoding="utf-8") as f:
        for a, e in cuentas:
            f.write(f"{a} {e}\n")


def resolver(q):
    for a, e in leer_cuentas():
        if q in (a, e):
            return a, e
    return None


def proteger(alias):
    """Mount folder is read-only while nothing is mounted on it."""
    ruta = ruta_cuenta(alias)
    try:
        os.makedirs(ruta, exist_ok=True)
    except OSError:
        return
    if not os.path.ismount(ruta):
        try:
            os.chmod(ruta, 0o555)
        except OSError:
            pass  # stale mount: the service cleans it up on start


def comprobar_instalacion():
    """install.sh installs the service; here we only complain if it is missing."""
    if not os.path.exists(UNIT):
        raise Fallo("The systemd service is missing. Run install.sh from the project folder.")


def _leer_cliente():
    datos = {}
    try:
        with open(CLIENTE, encoding="utf-8") as f:
            for linea in f:
                if "=" in linea:
                    k, v = linea.strip().split("=", 1)
                    datos[k.strip()] = v.strip()
    except FileNotFoundError:
        return None
    if datos.get(VAR_ID) and datos.get(VAR_SECRETO):
        return datos[VAR_ID], datos[VAR_SECRETO]
    return None


def _escribir_cliente(cid, sec):
    os.makedirs(CFG_DIR, exist_ok=True)
    fd = os.open(CLIENTE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(f"{VAR_ID}={cid}\n{VAR_SECRETO}={sec}\n")
    log.info("Client ID and secret saved to %s (the secret is not logged)", CLIENTE)


def quitar_cliente_de_conf():
    """Remove client_id/client_secret from gdrive's remotes in rclone.conf (they stay only in cliente.env)."""
    if not _leer_cliente() or not os.path.exists(RCLONE_CONF):
        return
    alias = {a for a, _e in leer_cuentas()}
    with open(RCLONE_CONF, encoding="utf-8") as f:
        lineas = f.readlines()
    nuevas, actual, quitadas = [], None, 0
    for linea in lineas:
        l = linea.strip()
        if l.startswith("[") and l.endswith("]"):
            actual = l[1:-1]
        clave = l.split("=", 1)[0].strip() if "=" in l else ""
        if actual in alias and clave in ("client_id", "client_secret"):
            quitadas += 1
            continue
        nuevas.append(linea)
    if not quitadas:
        return
    _reescribir_conf(nuevas)
    log.info("Removed %d copies of the ID/secret from rclone.conf (now only in cliente.env)", quitadas)


def _reescribir_conf(lineas):
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(RCLONE_CONF))
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.writelines(lineas)
    os.chmod(tmp, 0o600)
    os.replace(tmp, RCLONE_CONF)


def renombrar_remoto(viejo, nuevo):
    """rclone has no 'config rename': the [old] header is replaced by [new] in rclone.conf."""
    with open(RCLONE_CONF, encoding="utf-8") as f:
        lineas = f.readlines()
    hechas = 0
    for i, linea in enumerate(lineas):
        if linea.strip() == f"[{viejo}]":
            lineas[i] = f"[{nuevo}]\n"
            hechas += 1
    if hechas != 1:
        raise Fallo("Could not rename the remote in rclone.conf.")
    _reescribir_conf(lineas)


def cargar_cliente(preguntar=True):
    """Return (id, secret) and put them in the environment for rclone. If missing, ask once."""
    c = _leer_cliente()
    if not c:
        if not preguntar:
            return None
        print("First time: the client ID and secret of your Google Cloud app are needed.")
        cid = input("Client ID: ").strip()
        sec = getpass.getpass("Client secret (not shown): ").strip()
        if not cid or not sec:
            raise Fallo("Empty ID or secret.")
        _escribir_cliente(cid, sec)
        c = (cid, sec)
    os.environ[VAR_ID], os.environ[VAR_SECRETO] = c
    return c


# ============================================================ status
class _UnixHTTP(http.client.HTTPConnection):
    def __init__(self, ruta, timeout):
        super().__init__("localhost", timeout=timeout)
        self._ruta = ruta

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self._ruta)


def rc(alias, metodo):
    c = _UnixHTTP(os.path.join(RUN, f"rclone-drive-{alias}.sock"), timeout=2)
    try:
        c.request("POST", "/" + metodo, body="{}", headers={"Content-Type": "application/json"})
        r = c.getresponse()
        datos = r.read()
        if r.status != 200:
            raise OSError(f"rc {metodo}: HTTP {r.status}")
        return json.loads(datos)
    finally:
        c.close()


_SUCIOS = {}


def contar_sucios_cache(carpeta, ttl=60):
    t, n = _SUCIOS.get(carpeta, (0, 0))
    if time.monotonic() - t > ttl:
        n = contar_sucios(carpeta)
        _SUCIOS[carpeta] = (time.monotonic(), n)
    return n


def contar_sucios(carpeta):
    """Count cached files marked "Dirty" (not uploaded yet) in rclone's metadata folder."""
    n = 0
    for raiz, _d, archivos in os.walk(carpeta):
        for a in archivos:
            try:
                with open(os.path.join(raiz, a), encoding="utf-8") as f:
                    if json.load(f).get("Dirty"):
                        n += 1
            except (OSError, ValueError):
                pass
    return n


def procesos_usando(ruta):
    r = sh("fuser", "-m", ruta)
    pids = re.findall(r"\d+", r.stdout or "")
    if not pids:
        return []
    ps = sh("ps", "-o", "comm=", "-p", ",".join(pids))
    return sorted({l.strip() for l in ps.stdout.splitlines() if l.strip()})


def estado_cuenta(alias, email, con_procesos=False):
    ruta = ruta_cuenta(alias)
    e = {"alias": alias, "email": email, "ruta": ruta, "montada": os.path.ismount(ruta),
         "activo": None, "rc": False, "subidas": 0, "errores": 0, "bajadas": 0, "sucios": 0,
         "transfer": [], "procesos": [], "meta": os.path.join(CACHE, "vfsMeta", alias),
         "sin_autorizacion": False}
    try:
        dc = rc(alias, "vfs/stats")["diskCache"]
        e["subidas"] = dc.get("uploadsInProgress", 0) + dc.get("uploadsQueued", 0)
        e["errores"] = dc.get("erroredFiles", 0)
        e["meta"] = dc.get("pathMeta") or e["meta"]
        en_curso = rc(alias, "core/stats").get("transferring", []) or []
        e["transfer"] = [(t.get("name", "?"), t.get("percentage", 0)) for t in en_curso]
        e["bajadas"] = max(0, len(en_curso) - dc.get("uploadsInProgress", 0))
        e["rc"] = True
    except (OSError, ValueError, KeyError):
        e["sucios"] = contar_sucios(e["meta"]) if con_procesos else contar_sucios_cache(e["meta"])
    if con_procesos:
        e["activo"] = servicio_activo(alias)
        if e["montada"]:
            e["procesos"] = procesos_usando(ruta)
    if not e["montada"] or e["errores"] or e["sin_autorizacion"]:
        e["nivel"] = "error"
    elif e["subidas"] or e["bajadas"] or e["sucios"]:
        e["nivel"] = "sync"
    else:
        e["nivel"] = "ok"
    return e


def pendiente_de_subir(e):
    return e["subidas"] + e["errores"] + e["sucios"] > 0


def motivos_bloqueo(e):
    m = []
    if e["subidas"]:
        m.append(f"{e['subidas']} file(s) waiting to upload or uploading")
    if e["errores"]:
        m.append(f"{e['errores']} file(s) with upload errors (rclone keeps retrying)")
    if e["sucios"]:
        m.append(f"{e['sucios']} file(s) in the cache not uploaded yet")
    if e["procesos"]:
        m.append("folder in use by: " + ", ".join(e["procesos"]) +
                 " (copy in progress, open file or terminal inside)")
    if e["activo"] and not e["rc"]:
        m.append("cannot query rclone (old service? run 'gdrive list' and log out and in)")
    return m


def texto_estado(e):
    if not e["montada"]:
        return "Not mounted" + (f" · {e['sucios']} not uploaded in the cache" if e["sucios"] else "")
    p = []
    if e["sin_autorizacion"]:
        p.append(f"not authorized: run 'gdrive reconnect {e['alias']}'")
    if e["subidas"]:
        p.append(f"uploading {e['subidas']}")
    if e["bajadas"]:
        p.append(f"downloading {e['bajadas']}")
    if e["errores"]:
        p.append(f"{e['errores']} with errors")
    if e["sucios"]:
        p.append(f"{e['sucios']} not uploaded in the cache")
    if not e["rc"]:
        p.append("no response from rclone")
    return (p[0][0].upper() + ", ".join(p)[1:]) if p else "Up to date"


def estado_global(estados):
    if not estados:
        return "ok", "Google Drive: no accounts"
    if any(e["nivel"] == "error" for e in estados):
        return "error", "Google Drive: there are problems"
    if any(e["nivel"] == "sync" for e in estados):
        return "sync", "Google Drive: syncing"
    return "ok", "Google Drive: all up to date"


# ============================================================ duplicates
_RE_DUP = re.compile(r"ERROR\s*:\s*(.+?): duplicate normalized names detected")


_RE_AUTH = re.compile(r"invalid_grant|oauth2: cannot fetch token|couldn't fetch token|"
                      r"token (?:has been )?expired or revoked|unauthorized_client|Error 401",
                      re.IGNORECASE)


def hay_error_autorizacion(lineas):
    return any(_RE_AUTH.search(l) for l in lineas)


def carpetas_con_duplicados(lineas):
    carpetas = set()
    for l in lineas:
        m = _RE_DUP.search(l)
        if m:
            carpetas.add(posixpath.dirname(m.group(1).strip()))
    return carpetas


def deduplicar(alias, carpeta="", recursivo=True):
    cmd = [RCLONE, "dedupe", "--dedupe-mode", "rename", "-v", f"{alias}:{carpeta}"]
    if not recursivo:
        cmd[2:2] = ["--max-depth", "1"]
    r = sh(*cmd)
    texto = (r.stdout or "") + (r.stderr or "")
    renombrados = len(re.findall(r"renamed from", texto))
    borrados = len(re.findall(r"Deleted", texto))
    return r.returncode, renombrados, borrados, texto


# ============================================================ commands
TEMPORAL = "gdrive-nueva"  # remote name while authorizing, before the email is known


def normalizar_alias(a):
    return re.sub(r"[^a-z0-9_-]", "_", a.strip().lower())


def acceso_ok(alias):
    print("Checking access...")
    return sh(RCLONE, "lsd", f"{alias}:").returncode == 0


def correo_de(alias):
    """Email of the account authorized in the remote (asked to the Drive API)."""
    sh(RCLONE, "lsd", f"{alias}:")  # refreshes the token if needed
    try:
        dump = json.loads(sh(RCLONE, "config", "dump").stdout or "{}")
        token = json.loads(dump.get(alias, {}).get("token", "{}")).get("access_token")
        if not token:
            return None
        pet = urllib.request.Request("https://www.googleapis.com/drive/v3/about?fields=user(emailAddress)",
                                     headers={"Authorization": f"Bearer {token}"})
        with urllib.request.urlopen(pet, timeout=15) as r:
            return json.load(r)["user"]["emailAddress"].lower()
    except (OSError, ValueError, KeyError):
        return None


def crear_remoto(nombre, cid, sec):
    """Create and authorize the remote. If cancelled or failed, leave nothing half-done."""
    print("\n>>> The browser will open: pick the Google account you want to add.")
    print(">>> If it opens in a Chrome window with another account, on Google's screen click")
    print(">>> \"Use another account\", or copy the link http://127.0.0.1:53682/auth?... shown below")
    print(">>> and paste it into the Chrome window of the right account. Do not close this terminal.")
    print(">>> If it says 'Google hasn't verified this app': Advanced -> Go to rclone (unsafe).")
    print(">>> To cancel: Ctrl+C (nothing is left half-done).\n")
    ok = False
    try:
        r = subprocess.run([RCLONE, "config", "create", nombre, "drive",
                            "client_id", cid, "client_secret", sec, "scope", "drive"],
                           stdout=subprocess.DEVNULL)  # stdout would carry the token: not shown
        ok = r.returncode == 0 and acceso_ok(nombre)
    except KeyboardInterrupt:
        pass
    finally:
        if not ok and nombre in remotos():
            sh(RCLONE, "config", "delete", nombre)
            log.warning("add: authorization cancelled or failed; half-created remote deleted")
    if not ok:
        raise Fallo("Authorization cancelled or failed. Nothing was left half-done: repeat 'gdrive add'.")


def activar(alias, email, registrada):
    proteger(alias)
    systemctl("enable", "--now", servicio(alias))
    if not registrada:
        guardar_cuentas(leer_cuentas() + [(alias, email)])
    quitar_cliente_de_conf()
    for _ in range(10):
        if os.path.ismount(ruta_cuenta(alias)):
            print(f"Done: {email} mounted at {ruta_cuenta(alias)}")
            log.info("add %s: %s, mounted at %s", email, "reactivated" if registrada else "added", ruta_cuenta(alias))
            return 0
        time.sleep(1)
    log.warning("add %s: service enabled but not mounted yet", email)
    print("Warning: the service is enabled but it is not mounted yet.")
    print(f"Look at: journalctl --user -u {servicio(alias)} -n 30 --no-pager")
    return 0


def cmd_add(args):
    if len(args) > 1 or (args and "@" in args[0]):
        raise Fallo("Usage: gdrive add [alias]   (the account is picked in the browser)")
    pedido = normalizar_alias(args[0]) if args else None
    if args and not pedido:
        raise Fallo("Empty alias.")
    cuentas = dict(leer_cuentas())
    comprobar_instalacion()
    cid, sec = cargar_cliente()  # the service needs it too

    if pedido in cuentas:  # already registered account: just reactivate
        if pedido not in remotos() or not acceso_ok(pedido):
            raise Fallo(f"Account '{pedido}' has no access to Drive. Authorize it again: gdrive reconnect {pedido}")
        return activar(pedido, cuentas[pedido], registrada=True)

    log.info("add: start%s", f" (requested alias {pedido})" if pedido else "")
    if TEMPORAL in remotos():
        sh(RCLONE, "config", "delete", TEMPORAL)
    crear_remoto(TEMPORAL, cid, sec)
    try:
        email = correo_de(TEMPORAL)
        if not email:
            raise Fallo("Could not tell which account was authorized (offline?). Repeat 'gdrive add'.")
        print(f"Authorized account: {email}")
        for a, e in cuentas.items():
            if e == email:
                raise Fallo(f"{email} is already added as '{a}'. Nothing was changed.")
        alias = pedido or normalizar_alias(email.split("@")[0])
        while True:
            if alias and alias not in cuentas and alias != TEMPORAL:
                if alias not in remotos():
                    break
                if not acceso_ok(alias):  # leftovers of an earlier attempt that did not finish
                    sh(RCLONE, "config", "delete", alias)
                    log.warning("add: half-created remote '%s' from an earlier attempt, deleted", alias)
                    break
            alias = normalizar_alias(input(f"The name '{alias}' is already in use. Type another alias: "))
        renombrar_remoto(TEMPORAL, alias)
    except BaseException:
        if TEMPORAL in remotos():
            sh(RCLONE, "config", "delete", TEMPORAL)
        raise
    log.info("add %s: remote '%s' created and authorized", email, alias)
    return activar(alias, email, registrada=False)


def cmd_remove(args):
    force = any(a in ("--force", "-f") for a in args)
    resto = [a for a in args if a not in ("--force", "-f")]
    if len(resto) != 1 or resto[0].startswith("-"):
        raise Fallo("Usage: gdrive remove alias|email [--force]")
    cuenta = resolver(resto[0])
    if not cuenta:
        q = resto[0]
        if q in remotos() and not os.path.ismount(ruta_cuenta(q)):
            # leftovers of an 'add' that did not finish: remote without a registered account
            if input(f"'{q}' is not a registered account, but there is a stray remote with that name. "
                     "Delete it? [y/N] ").strip().lower() in ("y", "yes"):
                sh(RCLONE, "config", "delete", q)
                for sub in ("vfs", "vfsMeta"):
                    shutil.rmtree(os.path.join(CACHE, sub, q), ignore_errors=True)
                log.warning("remove %s: stray remote deleted", q)
                print(f"Stray remote '{q}' deleted.")
            return 0
        raise Fallo(f"There is no account '{q}' (see 'gdrive list').")
    alias, email = cuenta

    e = estado_cuenta(alias, email, con_procesos=True)
    motivos = motivos_bloqueo(e)
    log.info("remove %s (%s)%s: start", alias, email, " --force" if force else "")
    if motivos:
        log.warning("remove %s: pending: %s", alias, "; ".join(motivos))
        print(f"Account '{alias}' has pending items or cannot be checked:")
        for m in motivos:
            print("  - " + m)
        if not force:
            print("Nothing was done. Wait for it to finish (see 'gdrive list') and repeat.")
            print(f"To remove it anyway LOSING what is pending: gdrive remove {alias} --force")
            log.info("remove %s: blocked, nothing was done", alias)
            return 1
        print("WARNING: with --force everything pending upload will be lost.")

    r = input(f"Remove account '{alias}' (mount, remote and cache)? "
              "Nothing is deleted from your Drive in the cloud. [y/N] ").strip()
    if r.lower() not in ("y", "yes"):
        print("Cancelled. Nothing was done.")
        log.info("remove %s: cancelled by the user", alias)
        return 0

    ruta = ruta_cuenta(alias)
    systemctl("stop", servicio(alias))
    if not force:
        if contar_sucios(e["meta"]):
            systemctl("start", servicio(alias))
            raise Fallo("Pending files appeared just as it was stopping. It was mounted again "
                        "so they get uploaded. Nothing was deleted.")
        if os.path.ismount(ruta) and sh("fusermount3", "-u", ruta).returncode:
            systemctl("start", servicio(alias))
            raise Fallo("The folder is still in use. It was mounted again. Nothing was deleted.")
    elif os.path.ismount(ruta):
        sh("fusermount3", "-uz", ruta)

    systemctl("disable", servicio(alias))
    try:
        os.rmdir(ruta)
    except OSError:
        print(f"Warning: {ruta} is not empty or does not exist; it is not deleted.")
    if alias in remotos():
        sh(RCLONE, "config", "delete", alias)
    for sub in ("vfs", "vfsMeta"):
        shutil.rmtree(os.path.join(CACHE, sub, alias), ignore_errors=True)
    guardar_cuentas([c for c in leer_cuentas() if c[0] != alias])
    log.warning("remove %s (%s): REMOVED%s", alias, email, " with --force (pending items were lost)" if force and motivos else "")
    print(f"Account '{alias}' removed.")
    print("Remember to revoke access in the account itself: https://myaccount.google.com/permissions (app 'rclone').")
    return 0


def cmd_list(_args):
    cuentas = leer_cuentas()
    if not cuentas:
        print("No accounts registered.")
        return 0
    for alias, _e in cuentas:
        proteger(alias)
    for alias, email in cuentas:
        e = estado_cuenta(alias, email, con_procesos=True)
        corta = e["ruta"].replace(HOME, "~", 1)
        print(f"{email} -> {corta}  [{'active' if e['activo'] else 'stopped'}]  {texto_estado(e)}")
        for m in motivos_bloqueo(e):
            print("    - " + m)
        for nombre, pct in e["transfer"][:5]:
            print(f"    {nombre} ({pct} %)")
    return 0


def cmd_reconnect(args):
    if len(args) != 1:
        raise Fallo("Usage: gdrive reconnect alias|email")
    cuenta = resolver(args[0])
    if not cuenta:
        raise Fallo(f"There is no account '{args[0]}'.")
    alias, email = cuenta
    cargar_cliente()
    print(f">>> The browser will open. Pick the account: {email}")
    r = subprocess.run([RCLONE, "config", "reconnect", f"{alias}:"], stdout=subprocess.DEVNULL)
    if r.returncode:
        raise Fallo("Could not authorize again.")
    quitar_cliente_de_conf()
    otro = correo_de(alias)
    if otro and otro != email:
        log.error("reconnect %s: %s was authorized instead of %s", alias, otro, email)
        raise Fallo(f"You authorized {otro}, not {email}. Repeat 'gdrive reconnect {alias}' picking {email}.")
    systemctl("restart", servicio(alias))
    log.info("reconnect %s (%s): authorized again and mount restarted", alias, email)
    print(f"Done: {email} is authorized again.")
    return 0


def cmd_pending(_args):
    """For uninstall.sh: exit 1 if any account has pending or in-use items."""
    hay = False
    for alias, email in leer_cuentas():
        motivos = motivos_bloqueo(estado_cuenta(alias, email, con_procesos=True))
        if motivos:
            hay = True
            print(f"Account '{alias}' has pending or in-use items:")
            for m in motivos:
                print("  - " + m)
    return 1 if hay else 0


# ============================================================ GNOME trash -> Drive trash
class Papelera:
    """GNOME "trashes" files on a mount by moving them to <mount>/.Trash-<uid>, which for rclone is a
    real Drive folder. This sends them to the Drive trash instead and then removes that folder from
    Drive. It keeps no state that matters (the pending work is the folder itself), so after an
    interruption the next pass simply continues."""
    VACIA_S = 30     # quiet time before the empty .Trash folder is removed from Drive
    REPETIR_S = 90   # rclone's view of Drive may lag: items already sent are ignored for this long

    def __init__(self, purgar=None):
        self.purgar = purgar or self._purgar
        self.visto = {}
        self.intento = {}     # (alias, name) -> last attempt
        self.resuelto = {}    # (alias, name) -> when it was sent successfully
        self.vacia_desde = {}

    @staticmethod
    def _purgar(remoto, permanente=False):
        cmd = [RCLONE, "purge"] + (["--drive-use-trash=false"] if permanente else []) + [remoto]
        r = sh(*cmd)
        err = (r.stderr or "").strip()[-300:]
        # "not found" (exit code 3, or the text, which varies by backend): already gone, which is what we wanted
        gone = r.returncode == 3 or re.search(r"not found|no such file", err, re.IGNORECASE) is not None
        return r.returncode == 0 or gone, err

    def _enviar(self, alias, nombre, e, ruta):
        """Send one item to the Drive trash. Returns True if it was really sent now."""
        try:
            if os.path.isdir(ruta) and not os.path.islink(ruta):
                ok, err = self.purgar(f"{alias}:{nombre}/files/{e}")  # the folder goes as one unit
                if not ok:
                    raise OSError(err)
            else:
                os.remove(ruta)  # through the mount: rclone sends it to the Drive trash
            return True
        except FileNotFoundError:
            return False  # already gone (stale view)
        except OSError as ex:
            log.error("Trash: could not send %s:%s to the Drive trash: %s", alias, e, ex)
            return None

    def revisar(self, alias, ahora=None):
        """One pass for one mounted account. Returns how many items were sent to the Drive trash."""
        ahora = time.monotonic() if ahora is None else ahora
        nombre = f".Trash-{os.getuid()}"
        raiz = os.path.join(ruta_cuenta(alias), nombre)
        if not os.path.isdir(raiz):
            self.visto.pop(alias, None)
            self.vacia_desde.pop(alias, None)
            return 0
        archivos = os.path.join(raiz, "files")
        try:
            todas = sorted(os.listdir(archivos))
        except FileNotFoundError:
            todas = []
        except OSError:
            return 0  # cannot tell what is inside (e.g. a transient I/O error): never assume "empty"
        for d in (self.intento, self.resuelto):
            if len(d) > 1000:
                for k in [k for k, t in d.items() if ahora - t >= self.REPETIR_S]:
                    del d[k]
        # what still counts as pending: not already sent successfully a moment ago
        entradas = [e for e in todas if ahora - self.resuelto.get((alias, e), -1e9) >= self.REPETIR_S]

        if entradas:
            self.vacia_desde.pop(alias, None)
            estable = self.visto.get(alias) == entradas  # same list as the last pass: GNOME is done moving
            self.visto[alias] = entradas
            if not estable:
                return 0
            n = 0
            for e in entradas:
                clave = (alias, e)
                if ahora - self.intento.get(clave, -1e9) < self.REPETIR_S:
                    continue
                self.intento[clave] = ahora
                r = self._enviar(alias, nombre, e, os.path.join(archivos, e))
                if r is not None:
                    self.resuelto[clave] = ahora
                if r:
                    n += 1
            if n:
                log.info("Trash: %d item(s) of %s sent to the Drive trash", n, alias)
            return n

        self.visto.pop(alias, None)
        desde = self.vacia_desde.setdefault(alias, ahora)
        if ahora - desde >= self.VACIA_S and ahora - self.intento.get((alias, ""), -1e9) >= self.REPETIR_S:
            self.intento[(alias, "")] = ahora
            ok, err = self.purgar(f"{alias}:{nombre}", permanente=True)
            if ok:
                log.info("Trash: the empty %s folder was removed from Drive %s", nombre, alias)
            else:
                log.error("Trash: could not remove %s from Drive %s: %s", nombre, alias, err)
        return 0


# ============================================================ tray icon
def cmd_tray(_args):
    import gi
    gi.require_version("Gtk", "3.0")
    gi.require_version("AyatanaAppIndicator3", "0.1")
    from gi.repository import AyatanaAppIndicator3 as AI, GLib, Gtk

    INTERVALO_S = 3
    REGISTRO_S = 30
    GRACIA_INICIO_S = 90
    AVISO_PENDIENTE_S = 10 * 60
    AUTORIZACION_S = 60 * 60   # after seeing an authorization error, keep the account flagged this long
    ICONOS = {"ok": "folder-remote-symbolic", "sync": "emblem-synchronizing-symbolic",
              "error": "dialog-warning-symbolic"}

    def notificar(titulo, cuerpo, icono="dialog-warning-symbolic"):
        """No pop-up notifications on purpose: the icon and its menu show the status; this only logs."""
        nivel = logging.INFO if icono.startswith("dialog-information") else logging.WARNING
        log.log(nivel, "Notice: %s | %s", titulo, cuerpo.replace("\n", " "))

    class Bandeja(Gtk.Application):
        def __init__(self):
            super().__init__(application_id=APP_ID)
            self.ind = None
            self.firma = None
            self.cookie = 0
            self.inicio = time.monotonic()
            self.avisos = {}
            self.pendiente_desde = {}
            self.ultimo = []
            self.sin_autorizacion_hasta = {}  # alias -> instant (monotonic)
            self.dedupe_reciente = {}
            self.nivel_anterior = {}
            self.papelera = Papelera()

        def do_startup(self):
            Gtk.Application.do_startup(self)
            self.hold()
            self.ind = AI.Indicator.new(APP_ID, ICONOS["ok"], AI.IndicatorCategory.APPLICATION_STATUS)
            self.ind.set_status(AI.IndicatorStatus.ACTIVE)
            self.ind.set_title("Google Drive")
            self.construir_menu([], "Google Drive: checking…")
            log.info("Tray icon started (accounts: %s)", ", ".join(e for _a, e in leer_cuentas()) or "none")
            threading.Thread(target=self.trabajador, name="worker", daemon=True).start()

        def do_activate(self):
            pass

        # -- in the background: query rclone and read the log, without blocking the interface
        def trabajador(self):
            ultima_lectura = time.time()
            proxima_lectura = time.monotonic() + REGISTRO_S
            while True:
                if time.monotonic() >= proxima_lectura:
                    desde, ultima_lectura = ultima_lectura, time.time()
                    proxima_lectura = time.monotonic() + REGISTRO_S
                    self.leer_registro(desde)
                estados = []
                for alias, email in leer_cuentas():
                    e = estado_cuenta(alias, email)
                    if self.sin_autorizacion_hasta.get(alias, 0) > time.monotonic():
                        e["sin_autorizacion"] = True
                        e["nivel"] = "error"
                    estados.append(e)
                for e in estados:
                    if e["montada"]:
                        try:
                            self.papelera.revisar(e["alias"])
                        except Exception:  # never let the worker thread die
                            log.exception("Trash: unexpected error")
                GLib.idle_add(self.aplicar, estados)
                time.sleep(INTERVALO_S)

        def leer_registro(self, desde):
            for alias, email in leer_cuentas():
                try:
                    r = sh("journalctl", "--user", "-u", servicio(alias), "--since", f"@{int(desde)}",
                           "-o", "cat", "--no-pager")
                except OSError:
                    return
                lineas = (r.stdout or "").splitlines()
                if hay_error_autorizacion(lineas):
                    if self.sin_autorizacion_hasta.get(alias, 0) <= time.monotonic():
                        notificar(f"{email}: Google has revoked access",
                                  f"Authorize it again with: gdrive reconnect {alias}")
                    self.sin_autorizacion_hasta[alias] = time.monotonic() + AUTORIZACION_S
                for carpeta in carpetas_con_duplicados(lineas):
                    clave = (alias, carpeta)
                    if time.time() - self.dedupe_reciente.get(clave, 0) < 600:
                        continue
                    self.dedupe_reciente[clave] = time.time()
                    threading.Thread(target=self.deduplicar, args=(alias, email, carpeta), daemon=True).start()

        def deduplicar(self, alias, email, carpeta):
            log.info("Duplicates detected in %s:%s, deduplicating", alias, carpeta or "/")
            codigo, ren, bor, texto = deduplicar(alias, carpeta, recursivo=False)
            sitio = carpeta or "the root"
            if codigo:
                log.error("dedupe %s:%s failed (code %s): %s", alias, carpeta or "/", codigo, texto.strip()[-500:])
            if codigo:
                notificar(f"Duplicates in {email}", f"Could not rename the duplicates in {sitio}.")
            elif ren or bor:
                notificar(f"Duplicates in {email}",
                          f"In {sitio}: {ren} renamed with -1, -2…; {bor} identical copy(ies) sent to the Drive trash.",
                          "dialog-information-symbolic")

        # -- in the interface
        def aplicar(self, estados):
            self.ultimo = estados
            nivel, titulo = estado_global(estados)
            self.ind.set_icon_full(ICONOS[nivel], titulo)
            firma = json.dumps([(e["email"], texto_estado(e), e["transfer"][:3]) for e in estados] + [titulo])
            if firma != self.firma:
                self.firma = firma
                self.construir_menu(estados, titulo)
            for e in estados:
                if self.nivel_anterior.get(e["alias"]) != e["nivel"]:
                    log.info("%s: %s -> %s (%s)", e["alias"], self.nivel_anterior.get(e["alias"], "start"),
                             e["nivel"], texto_estado(e))
                    self.nivel_anterior[e["alias"]] = e["nivel"]
            self.revisar_avisos(estados)
            self.revisar_inhibicion(estados)
            return False

        def revisar_avisos(self, estados):
            ahora = time.monotonic()
            for e in estados:
                ya = self.avisos.setdefault(e["alias"], set())
                if not e["montada"]:
                    if ahora - self.inicio > GRACIA_INICIO_S and "desmontada" not in ya:
                        notificar(f"{e['email']} is not mounted",
                                  f"The folder {e['ruta']} is not connected to Drive.\n"
                                  f"Look at: journalctl --user -u {servicio(e['alias'])} -n 30")
                        ya.add("desmontada")
                else:
                    ya.discard("desmontada")
                if e["errores"]:
                    if "errores" not in ya:
                        notificar(f"Upload errors in {e['email']}",
                                  f"{e['errores']} file(s) could not be uploaded; rclone keeps trying.")
                        ya.add("errores")
                else:
                    ya.discard("errores")
                if pendiente_de_subir(e):
                    desde = self.pendiente_desde.setdefault(e["alias"], ahora)
                    if ahora - desde > AVISO_PENDIENTE_S and "atascado" not in ya:
                        notificar(f"Pending uploads in {e['email']}",
                                  f"There have been files waiting to upload for more than {AVISO_PENDIENTE_S // 60} minutes.")
                        ya.add("atascado")
                else:
                    self.pendiente_desde.pop(e["alias"], None)
                    ya.discard("atascado")

        def revisar_inhibicion(self, estados):
            hay = [e["email"] for e in estados if pendiente_de_subir(e)]
            if hay and not self.cookie:
                self.cookie = self.inhibit(None, Gtk.ApplicationInhibitFlags.LOGOUT,
                                           "There are Google Drive files not uploaded yet: " + ", ".join(hay))
                log.info("Shutdown warning ENABLED (pending in: %s)", ", ".join(hay))
            elif not hay and self.cookie:
                self.uninhibit(self.cookie)
                self.cookie = 0
                log.info("Shutdown warning removed (everything uploaded)")

        def construir_menu(self, estados, titulo):
            menu = Gtk.Menu()
            cab = Gtk.MenuItem(label=titulo)
            cab.set_sensitive(False)
            menu.append(cab)
            menu.append(Gtk.SeparatorMenuItem())
            if not estados and not titulo.endswith("…"):
                vacio = Gtk.MenuItem(label="No accounts (add them with: gdrive add)")
                vacio.set_sensitive(False)
                menu.append(vacio)
            for e in estados:
                corta = e["ruta"].replace(HOME, "~", 1)
                item = Gtk.MenuItem(label=f"{e['email']}  →  {corta}")
                item.connect("activate", lambda _w, r=e["ruta"]: subprocess.Popen(["xdg-open", r]))
                menu.append(item)
                est = Gtk.MenuItem(label="      " + texto_estado(e))
                est.set_sensitive(False)
                menu.append(est)
                for nombre, pct in e["transfer"][:3]:
                    t = Gtk.MenuItem(label=f"      {os.path.basename(nombre)} ({pct} %)")
                    t.set_sensitive(False)
                    menu.append(t)
            menu.append(Gtk.SeparatorMenuItem())
            salir = Gtk.MenuItem(label="Close this icon")
            salir.connect("activate", self.salir)
            menu.append(salir)
            menu.show_all()
            self.ind.set_menu(menu)

        def salir(self, _w):
            if any(pendiente_de_subir(e) for e in self.ultimo):
                d = Gtk.MessageDialog(message_type=Gtk.MessageType.WARNING,
                                      buttons=Gtk.ButtonsType.OK_CANCEL, text="There are files not uploaded yet")
                d.format_secondary_text("They will keep uploading anyway, but without this icon there will be no "
                                        "notices or shutdown protection. Close the icon?")
                r = d.run()
                d.destroy()
                if r != Gtk.ResponseType.OK:
                    return
            log.info("Tray icon closed by the user")
            self.release()
            self.quit()

    return Bandeja().run([sys.argv[0]])


ORDENES = {"add": cmd_add, "remove": cmd_remove, "list": cmd_list,
           "reconnect": cmd_reconnect, "tray": cmd_tray, "pending": cmd_pending}


def main(argv):
    if not argv or argv[0] not in ORDENES:
        print(__doc__.strip())
        return 1
    iniciar_registro("tray" if argv[0] == "tray" else "cli")
    try:
        if argv[0] != "add":
            cargar_cliente(preguntar=False)
        return ORDENES[argv[0]](argv[1:]) or 0
    except Fallo as err:
        log.error("%s: %s", " ".join(argv[:2]), err)
        print(f"Error: {err}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nCancelled.")
        return 130


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
