#!/usr/bin/env python3
"""gdrive: cuentas de Google Drive montadas con rclone (órdenes + icono en la barra).

Uso:
  gdrive add [alias]                     añade la cuenta que elijas en el navegador (o reactiva una ya registrada)
  gdrive remove alias|correo [--force]   quita la cuenta; se niega si hay algo pendiente
  gdrive list                            cuentas, estado y lo pendiente
  gdrive reconectar alias|correo         vuelve a autorizar una cuenta (si Google invalidó el acceso)
  gdrive bandeja                         icono en la barra (lo lanza el inicio de sesión)

Cada cuenta = un remoto de rclone + la carpeta ~/Drive/<alias> + el servicio rclone-drive@<alias>.
Registro de eventos: ~/.local/state/gdrive/gdrive.log
El ID y el secreto de cliente están SOLO en ~/.config/gdrive-cuentas/cliente.env
(rclone.conf guarda únicamente los tokens de cada cuenta).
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
    """Registro en archivo (rota a 1 MB, guarda 3 antiguos). Nunca se apuntan secretos."""
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    h = logging.handlers.RotatingFileHandler(LOG, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    h.setFormatter(logging.Formatter(f"%(asctime)s %(levelname)-7s [{origen}] %(message)s",
                                     "%Y-%m-%d %H:%M:%S"))
    log.addHandler(h)
    log.setLevel(logging.INFO)

    def sin_capturar(tipo, valor, traza):
        log.critical("Error no controlado", exc_info=(tipo, valor, traza))
        sys.__excepthook__(tipo, valor, traza)

    sys.excepthook = sin_capturar
    threading.excepthook = lambda a: log.critical(
        "Error no controlado en hilo %s", a.thread.name if a.thread else "?",
        exc_info=(a.exc_type, a.exc_value, a.exc_traceback))

PLANTILLA = """\
[Unit]
Description=Google Drive (%i) con rclone

[Service]
Type=notify
EnvironmentFile=%h/.config/gdrive-cuentas/cliente.env
ExecStartPre=-/usr/bin/fusermount3 -uz %h/Drive/%i
ExecStartPre=-/usr/bin/chmod u+w %h/Drive/%i
ExecStart=/usr/local/bin/rclone mount %i: %h/Drive/%i --vfs-cache-mode full --vfs-cache-max-size 10G --vfs-cache-max-age 72h --poll-interval 1m --rc --rc-addr unix://%t/rclone-drive-%i.sock
ExecStopPost=-/usr/bin/chmod a-w %h/Drive/%i
Restart=on-failure
RestartSec=15

[Install]
WantedBy=default.target
"""


class Fallo(Exception):
    pass


# ============================================================ utilidades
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
    """Carpeta de montaje en solo lectura mientras no está montada."""
    ruta = ruta_cuenta(alias)
    try:
        os.makedirs(ruta, exist_ok=True)
    except OSError:
        return
    if not os.path.ismount(ruta):
        try:
            os.chmod(ruta, 0o555)
        except OSError:
            pass  # montaje colgado: el servicio lo limpia al arrancar


def asegurar_plantilla():
    actual = None
    if os.path.exists(UNIT):
        with open(UNIT, encoding="utf-8") as f:
            actual = f.read()
    if actual == PLANTILLA:
        return False
    os.makedirs(os.path.dirname(UNIT), exist_ok=True)
    with open(UNIT, "w", encoding="utf-8") as f:
        f.write(PLANTILLA)
    systemctl("daemon-reload")
    log.info("Plantilla del servicio %s", "actualizada" if actual is not None else "creada")
    return actual is not None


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
    log.info("Guardados ID y secreto de cliente en %s (el secreto no se registra)", CLIENTE)


def quitar_cliente_de_conf():
    """Borra client_id/client_secret de los remotos de gdrive en rclone.conf (quedan solo en cliente.env)."""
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
    log.info("Quitadas %d copias del ID/secreto de rclone.conf (ahora solo en cliente.env)", quitadas)


def _reescribir_conf(lineas):
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(RCLONE_CONF))
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.writelines(lineas)
    os.chmod(tmp, 0o600)
    os.replace(tmp, RCLONE_CONF)


def renombrar_remoto(viejo, nuevo):
    """rclone no tiene 'config rename': se cambia la cabecera [viejo] por [nuevo] en rclone.conf."""
    with open(RCLONE_CONF, encoding="utf-8") as f:
        lineas = f.readlines()
    hechas = 0
    for i, linea in enumerate(lineas):
        if linea.strip() == f"[{viejo}]":
            lineas[i] = f"[{nuevo}]\n"
            hechas += 1
    if hechas != 1:
        raise Fallo("No se pudo renombrar el remoto en rclone.conf.")
    _reescribir_conf(lineas)


def cargar_cliente(preguntar=True):
    """Devuelve (id, secreto) y los deja en el entorno para rclone. Si faltan, los pide (una sola vez)."""
    c = _leer_cliente()
    if not c:
        if not preguntar:
            return None
        print("Primera vez: hace falta el ID y el secreto de cliente de tu app de Google Cloud.")
        cid = input("ID de cliente: ").strip()
        sec = getpass.getpass("Secreto de cliente (no se muestra): ").strip()
        if not cid or not sec:
            raise Fallo("ID o secreto vacío.")
        _escribir_cliente(cid, sec)
        c = (cid, sec)
    os.environ[VAR_ID], os.environ[VAR_SECRETO] = c
    return c


# ============================================================ estado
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
        m.append(f"{e['subidas']} archivo(s) esperando subida o subiéndose")
    if e["errores"]:
        m.append(f"{e['errores']} archivo(s) con error de subida (rclone los reintenta)")
    if e["sucios"]:
        m.append(f"{e['sucios']} archivo(s) en la caché sin subir todavía")
    if e["procesos"]:
        m.append("carpeta en uso por: " + ", ".join(e["procesos"]) +
                 " (copia en curso, archivo abierto o terminal dentro)")
    if e["activo"] and not e["rc"]:
        m.append("no se puede consultar a rclone (¿servicio antiguo? ejecuta 'gdrive list' y cierra sesión)")
    return m


def texto_estado(e):
    if not e["montada"]:
        return "No montada" + (f" · {e['sucios']} sin subir en la caché" if e["sucios"] else "")
    p = []
    if e["sin_autorizacion"]:
        p.append(f"sin autorización: ejecuta 'gdrive reconectar {e['alias']}'")
    if e["subidas"]:
        p.append(f"subiendo {e['subidas']}")
    if e["bajadas"]:
        p.append(f"bajando {e['bajadas']}")
    if e["errores"]:
        p.append(f"{e['errores']} con error")
    if e["sucios"]:
        p.append(f"{e['sucios']} sin subir en la caché")
    if not e["rc"]:
        p.append("sin respuesta de rclone")
    return (p[0][0].upper() + ", ".join(p)[1:]) if p else "Al día"


def estado_global(estados):
    if not estados:
        return "ok", "Google Drive: sin cuentas"
    if any(e["nivel"] == "error" for e in estados):
        return "error", "Google Drive: hay problemas"
    if any(e["nivel"] == "sync" for e in estados):
        return "sync", "Google Drive: sincronizando"
    return "ok", "Google Drive: todo al día"


# ============================================================ duplicados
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


# ============================================================ órdenes
TEMPORAL = "gdrive-nueva"  # nombre del remoto mientras se autoriza y aún no se sabe el correo


def normalizar_alias(a):
    return re.sub(r"[^a-z0-9_-]", "_", a.strip().lower())


def acceso_ok(alias):
    print("Comprobando acceso...")
    return sh(RCLONE, "lsd", f"{alias}:").returncode == 0


def correo_de(alias):
    """Correo de la cuenta autorizada en el remoto (lo pregunta a la API de Drive)."""
    sh(RCLONE, "lsd", f"{alias}:")  # refresca el token si hace falta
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
    """Crea y autoriza el remoto. Si se cancela o falla, no deja nada a medias."""
    print("\n>>> Se abrirá el navegador: elige la cuenta de Google que quieras añadir.")
    print(">>> Si se abre en una ventana de Chrome con otra cuenta, en la pantalla de Google pulsa")
    print(">>> «Usar otra cuenta», o copia el enlace http://127.0.0.1:53682/auth?... que sale abajo")
    print(">>> y pégalo en la ventana de Chrome de la cuenta correcta. No cierres esta terminal.")
    print(">>> Si sale 'Google no ha verificado esta aplicación': Configuración avanzada -> Ir a rclone (no seguro).")
    print(">>> Para cancelar: Ctrl+C (no queda nada a medias).\n")
    ok = False
    try:
        r = subprocess.run([RCLONE, "config", "create", nombre, "drive",
                            "client_id", cid, "client_secret", sec, "scope", "drive"],
                           stdout=subprocess.DEVNULL)  # stdout llevaría el token: no se muestra
        ok = r.returncode == 0 and acceso_ok(nombre)
    except KeyboardInterrupt:
        pass
    finally:
        if not ok and nombre in remotos():
            sh(RCLONE, "config", "delete", nombre)
            log.warning("add: autorización cancelada o fallida; remoto a medias borrado")
    if not ok:
        raise Fallo("Autorización cancelada o fallida. No ha quedado nada a medias: repite 'gdrive add'.")


def activar(alias, email, registrada):
    proteger(alias)
    if asegurar_plantilla():
        print("Aviso: se ha actualizado el servicio; las demás cuentas lo usarán tras cerrar sesión y volver a entrar.")
    systemctl("enable", "--now", servicio(alias))
    if not registrada:
        guardar_cuentas(leer_cuentas() + [(alias, email)])
    quitar_cliente_de_conf()
    for _ in range(10):
        if os.path.ismount(ruta_cuenta(alias)):
            print(f"Listo: {email} montada en {ruta_cuenta(alias)}")
            log.info("add %s: %s, montada en %s", email, "reactivada" if registrada else "añadida", ruta_cuenta(alias))
            return 0
        time.sleep(1)
    log.warning("add %s: servicio activado pero no aparece montada", email)
    print("Aviso: el servicio está activado pero aún no aparece montado.")
    print(f"Mira: journalctl --user -u {servicio(alias)} -n 30 --no-pager")
    return 0


def cmd_add(args):
    if len(args) > 1 or (args and "@" in args[0]):
        raise Fallo("Uso: gdrive add [alias]   (la cuenta se elige en el navegador)")
    pedido = normalizar_alias(args[0]) if args else None
    if args and not pedido:
        raise Fallo("Alias vacío.")
    cuentas = dict(leer_cuentas())
    cid, sec = cargar_cliente()  # el servicio también lo necesita

    if pedido in cuentas:  # cuenta ya registrada: solo reactivar
        if pedido not in remotos() or not acceso_ok(pedido):
            raise Fallo(f"La cuenta '{pedido}' no tiene acceso a Drive. Vuelve a autorizarla: gdrive reconectar {pedido}")
        return activar(pedido, cuentas[pedido], registrada=True)

    log.info("add: inicio%s", f" (alias pedido {pedido})" if pedido else "")
    if TEMPORAL in remotos():
        sh(RCLONE, "config", "delete", TEMPORAL)
    crear_remoto(TEMPORAL, cid, sec)
    try:
        email = correo_de(TEMPORAL)
        if not email:
            raise Fallo("No se pudo saber qué cuenta se ha autorizado (¿sin conexión?). Repite 'gdrive add'.")
        print(f"Cuenta autorizada: {email}")
        for a, e in cuentas.items():
            if e == email:
                raise Fallo(f"{email} ya está añadida como '{a}'. No se ha cambiado nada.")
        alias = pedido or normalizar_alias(email.split("@")[0])
        while True:
            if alias and alias not in cuentas and alias != TEMPORAL:
                if alias not in remotos():
                    break
                if not acceso_ok(alias):  # restos de un intento anterior que no terminó
                    sh(RCLONE, "config", "delete", alias)
                    log.warning("add: remoto '%s' a medias de un intento anterior, borrado", alias)
                    break
            alias = normalizar_alias(input(f"El nombre '{alias}' ya está en uso. Escribe otro alias: "))
        renombrar_remoto(TEMPORAL, alias)
    except BaseException:
        if TEMPORAL in remotos():
            sh(RCLONE, "config", "delete", TEMPORAL)
        raise
    log.info("add %s: remoto '%s' creado y autorizado", email, alias)
    return activar(alias, email, registrada=False)


def cmd_remove(args):
    force = any(a in ("--force", "-f") for a in args)
    resto = [a for a in args if a not in ("--force", "-f")]
    if len(resto) != 1 or resto[0].startswith("-"):
        raise Fallo("Uso: gdrive remove alias|correo [--force]")
    cuenta = resolver(resto[0])
    if not cuenta:
        q = resto[0]
        if q in remotos() and not os.path.ismount(ruta_cuenta(q)):
            # restos de un 'add' que no terminó: remoto sin cuenta registrada
            if input(f"'{q}' no es una cuenta registrada, pero hay un remoto suelto con ese nombre. "
                     "¿Borrarlo? [s/N] ").strip().lower() in ("s", "y"):
                sh(RCLONE, "config", "delete", q)
                for sub in ("vfs", "vfsMeta"):
                    shutil.rmtree(os.path.join(CACHE, sub, q), ignore_errors=True)
                log.warning("remove %s: remoto suelto borrado", q)
                print(f"Remoto suelto '{q}' borrado.")
            return 0
        raise Fallo(f"No hay ninguna cuenta '{q}' (mira 'gdrive list').")
    alias, email = cuenta

    e = estado_cuenta(alias, email, con_procesos=True)
    motivos = motivos_bloqueo(e)
    log.info("remove %s (%s)%s: inicio", alias, email, " --force" if force else "")
    if motivos:
        log.warning("remove %s: pendiente: %s", alias, "; ".join(motivos))
        print(f"La cuenta '{alias}' tiene cosas pendientes o no se puede comprobar:")
        for m in motivos:
            print("  - " + m)
        if not force:
            print("No se ha hecho nada. Espera a que termine (mira 'gdrive list') y repite.")
            print(f"Para quitarla igualmente PERDIENDO lo pendiente: gdrive remove {alias} --force")
            log.info("remove %s: bloqueado, no se ha hecho nada", alias)
            return 1
        print("ATENCIÓN: con --force se perderá todo lo que esté pendiente de subir.")

    r = input(f"¿Quitar la cuenta '{alias}' (montaje, remoto y caché)? "
              "No borra nada de tu Drive en la nube. [s/N] ").strip()
    if r.lower() not in ("s", "y"):
        print("Cancelado. No se ha hecho nada.")
        log.info("remove %s: cancelado por el usuario", alias)
        return 0

    ruta = ruta_cuenta(alias)
    systemctl("stop", servicio(alias))
    if not force:
        if contar_sucios(e["meta"]):
            systemctl("start", servicio(alias))
            raise Fallo("Han aparecido archivos pendientes justo al parar. Se ha vuelto a montar "
                        "para que se suban. No se ha borrado nada.")
        if os.path.ismount(ruta) and sh("fusermount3", "-u", ruta).returncode:
            systemctl("start", servicio(alias))
            raise Fallo("La carpeta sigue en uso. Se ha vuelto a montar. No se ha borrado nada.")
    elif os.path.ismount(ruta):
        sh("fusermount3", "-uz", ruta)

    systemctl("disable", servicio(alias))
    try:
        os.rmdir(ruta)
    except OSError:
        print(f"Aviso: {ruta} no está vacía o no existe; no se borra.")
    if alias in remotos():
        sh(RCLONE, "config", "delete", alias)
    for sub in ("vfs", "vfsMeta"):
        shutil.rmtree(os.path.join(CACHE, sub, alias), ignore_errors=True)
    guardar_cuentas([c for c in leer_cuentas() if c[0] != alias])
    log.warning("remove %s (%s): QUITADA%s", alias, email, " con --force (lo pendiente se ha perdido)" if force and motivos else "")
    print(f"Cuenta '{alias}' quitada.")
    print("Recuerda revocar el acceso en la propia cuenta: https://myaccount.google.com/permissions (app 'rclone').")
    return 0


def cmd_list(_args):
    cuentas = leer_cuentas()
    if not cuentas:
        print("No hay cuentas registradas.")
        return 0
    if asegurar_plantilla():
        print("Se ha actualizado el servicio: cierra sesión y vuelve a entrar para que las cuentas lo usen.\n")
    for alias, _e in cuentas:
        proteger(alias)
    for alias, email in cuentas:
        e = estado_cuenta(alias, email, con_procesos=True)
        corta = e["ruta"].replace(HOME, "~", 1)
        print(f"{email} -> {corta}  [{'activo' if e['activo'] else 'parado'}]  {texto_estado(e)}")
        for m in motivos_bloqueo(e):
            print("    - " + m)
        for nombre, pct in e["transfer"][:5]:
            print(f"    {nombre} ({pct} %)")
    return 0


def cmd_reconectar(args):
    if len(args) != 1:
        raise Fallo("Uso: gdrive reconectar alias|correo")
    cuenta = resolver(args[0])
    if not cuenta:
        raise Fallo(f"No hay ninguna cuenta '{args[0]}'.")
    alias, email = cuenta
    cargar_cliente()
    print(f">>> Se abrirá el navegador. Elige la cuenta: {email}")
    r = subprocess.run([RCLONE, "config", "reconnect", f"{alias}:"], stdout=subprocess.DEVNULL)
    if r.returncode:
        raise Fallo("No se pudo volver a autorizar.")
    quitar_cliente_de_conf()
    otro = correo_de(alias)
    if otro and otro != email:
        log.error("reconectar %s: se autorizó %s en vez de %s", alias, otro, email)
        raise Fallo(f"Has autorizado {otro}, no {email}. Repite 'gdrive reconectar {alias}' eligiendo {email}.")
    systemctl("restart", servicio(alias))
    log.info("reconectar %s (%s): autorizada de nuevo y montaje reiniciado", alias, email)
    print(f"Listo: {email} vuelve a estar autorizada.")
    return 0


# ============================================================ icono en la barra
def cmd_bandeja(_args):
    import gi
    gi.require_version("Gtk", "3.0")
    gi.require_version("AyatanaAppIndicator3", "0.1")
    from gi.repository import AyatanaAppIndicator3 as AI, GLib, Gtk

    INTERVALO_S = 3
    REGISTRO_S = 30
    GRACIA_INICIO_S = 90
    AVISO_PENDIENTE_S = 10 * 60
    AUTORIZACION_S = 60 * 60   # tras ver un error de autorización, marcarlo durante este tiempo
    ICONOS = {"ok": "folder-remote-symbolic", "sync": "emblem-synchronizing-symbolic",
              "error": "dialog-warning-symbolic"}

    def notificar(titulo, cuerpo, icono="dialog-warning-symbolic"):
        nivel = logging.INFO if icono.startswith("dialog-information") else logging.WARNING
        log.log(nivel, "Aviso: %s | %s", titulo, cuerpo.replace("\n", " "))
        try:
            subprocess.Popen(["notify-send", "-a", "Google Drive", "-i", icono, titulo, cuerpo])
        except OSError:
            log.error("No se pudo mostrar la notificación (notify-send)")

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
            self.sin_autorizacion_hasta = {}  # alias -> instante (monotonic)
            self.dedupe_reciente = {}
            self.nivel_anterior = {}

        def do_startup(self):
            Gtk.Application.do_startup(self)
            self.hold()
            self.ind = AI.Indicator.new(APP_ID, ICONOS["ok"], AI.IndicatorCategory.APPLICATION_STATUS)
            self.ind.set_status(AI.IndicatorStatus.ACTIVE)
            self.ind.set_title("Google Drive")
            self.construir_menu([], "Google Drive: comprobando…")
            log.info("Icono iniciado (cuentas: %s)", ", ".join(e for _a, e in leer_cuentas()) or "ninguna")
            threading.Thread(target=self.trabajador, name="trabajador", daemon=True).start()

        def do_activate(self):
            pass

        # -- en segundo plano: consultar a rclone y leer el registro, sin bloquear la interfaz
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
                        notificar(f"{email}: Google ha retirado el acceso",
                                  f"Vuelve a autorizarla con: gdrive reconectar {alias}")
                    self.sin_autorizacion_hasta[alias] = time.monotonic() + AUTORIZACION_S
                for carpeta in carpetas_con_duplicados(lineas):
                    clave = (alias, carpeta)
                    if time.time() - self.dedupe_reciente.get(clave, 0) < 600:
                        continue
                    self.dedupe_reciente[clave] = time.time()
                    threading.Thread(target=self.deduplicar, args=(alias, email, carpeta), daemon=True).start()

        def deduplicar(self, alias, email, carpeta):
            log.info("Duplicados detectados en %s:%s, deduplicando", alias, carpeta or "/")
            codigo, ren, bor, texto = deduplicar(alias, carpeta, recursivo=False)
            sitio = carpeta or "la raíz"
            if codigo:
                log.error("dedupe %s:%s falló (código %s): %s", alias, carpeta or "/", codigo, texto.strip()[-500:])
            if codigo:
                notificar(f"Duplicados en {email}", f"No se pudieron renombrar los repetidos de {sitio}.")
            elif ren or bor:
                notificar(f"Duplicados en {email}",
                          f"En {sitio}: {ren} renombrado(s) con -1, -2…; {bor} copia(s) idéntica(s) a la papelera de Drive.",
                          "dialog-information-symbolic")

        # -- en la interfaz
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
                    log.info("%s: %s -> %s (%s)", e["alias"], self.nivel_anterior.get(e["alias"], "inicio"),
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
                        notificar(f"{e['email']} no está montada",
                                  f"La carpeta {e['ruta']} no está conectada a Drive.\n"
                                  f"Mira: journalctl --user -u {servicio(e['alias'])} -n 30")
                        ya.add("desmontada")
                else:
                    ya.discard("desmontada")
                if e["errores"]:
                    if "errores" not in ya:
                        notificar(f"Errores al subir en {e['email']}",
                                  f"{e['errores']} archivo(s) no se han podido subir; rclone lo sigue intentando.")
                        ya.add("errores")
                else:
                    ya.discard("errores")
                if pendiente_de_subir(e):
                    desde = self.pendiente_desde.setdefault(e["alias"], ahora)
                    if ahora - desde > AVISO_PENDIENTE_S and "atascado" not in ya:
                        notificar(f"Subidas pendientes en {e['email']}",
                                  f"Hay archivos sin subir desde hace más de {AVISO_PENDIENTE_S // 60} minutos.")
                        ya.add("atascado")
                else:
                    self.pendiente_desde.pop(e["alias"], None)
                    ya.discard("atascado")

        def revisar_inhibicion(self, estados):
            hay = [e["email"] for e in estados if pendiente_de_subir(e)]
            if hay and not self.cookie:
                self.cookie = self.inhibit(None, Gtk.ApplicationInhibitFlags.LOGOUT,
                                           "Hay archivos de Google Drive sin subir: " + ", ".join(hay))
                log.info("Aviso al apagar ACTIVADO (pendiente en: %s)", ", ".join(hay))
            elif not hay and self.cookie:
                self.uninhibit(self.cookie)
                self.cookie = 0
                log.info("Aviso al apagar retirado (todo subido)")

        def construir_menu(self, estados, titulo):
            menu = Gtk.Menu()
            cab = Gtk.MenuItem(label=titulo)
            cab.set_sensitive(False)
            menu.append(cab)
            menu.append(Gtk.SeparatorMenuItem())
            if not estados and not titulo.endswith("…"):
                vacio = Gtk.MenuItem(label="No hay cuentas (añádelas con: gdrive add)")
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
            salir = Gtk.MenuItem(label="Cerrar este icono")
            salir.connect("activate", self.salir)
            menu.append(salir)
            menu.show_all()
            self.ind.set_menu(menu)

        def salir(self, _w):
            if any(pendiente_de_subir(e) for e in self.ultimo):
                d = Gtk.MessageDialog(message_type=Gtk.MessageType.WARNING,
                                      buttons=Gtk.ButtonsType.OK_CANCEL, text="Hay archivos sin subir")
                d.format_secondary_text("Se seguirán subiendo igual, pero sin este icono no habrá "
                                        "avisos ni protección al apagar. ¿Cerrar el icono?")
                r = d.run()
                d.destroy()
                if r != Gtk.ResponseType.OK:
                    return
            log.info("Icono cerrado por el usuario")
            self.release()
            self.quit()

    return Bandeja().run([sys.argv[0]])


ORDENES = {"add": cmd_add, "remove": cmd_remove, "list": cmd_list,
           "reconectar": cmd_reconectar, "bandeja": cmd_bandeja}


def main(argv):
    if not argv or argv[0] not in ORDENES:
        print(__doc__.strip())
        return 1
    iniciar_registro("bandeja" if argv[0] == "bandeja" else "cli")
    try:
        if argv[0] != "add":
            cargar_cliente(preguntar=False)
        return ORDENES[argv[0]](argv[1:]) or 0
    except Fallo as err:
        log.error("%s: %s", " ".join(argv[:2]), err)
        print(f"Error: {err}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nCancelado.")
        return 130


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
