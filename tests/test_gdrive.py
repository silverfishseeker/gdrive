"""Tests for the pure parts of gdrive. Run: python3 -m unittest discover -s tests -t . -p test_gdrive.py"""
import importlib.machinery
import importlib.util
import os
import sys
import tempfile
import unittest

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def cargar(home):
    os.environ["HOME"] = home
    os.environ["RCLONE_CONFIG"] = os.path.join(home, "rclone.conf")
    cargador = importlib.machinery.SourceFileLoader("gdrive_mod", os.path.join(RAIZ, "gdrive.py"))
    spec = importlib.util.spec_from_loader("gdrive_mod", cargador)
    mod = importlib.util.module_from_spec(spec)
    cargador.exec_module(mod)
    return mod


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home_antes = os.environ.get("HOME")
        self.g = cargar(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()
        if self.home_antes is not None:
            os.environ["HOME"] = self.home_antes


def estado(**kw):
    e = {"alias": "a", "email": "a@x.com", "ruta": "/r", "montada": True, "activo": True, "rc": True,
         "subidas": 0, "errores": 0, "bajadas": 0, "sucios": 0, "transfer": [], "procesos": [],
         "meta": "/m", "sin_autorizacion": False, "nivel": "ok"}
    e.update(kw)
    return e


class TestTexto(Base):
    def test_alias(self):
        self.assertEqual(self.g.normalizar_alias(" Pablo.Ana@X "), "pablo_ana_x")

    def test_pendiente(self):
        self.assertFalse(self.g.pendiente_de_subir(estado()))
        self.assertTrue(self.g.pendiente_de_subir(estado(sucios=1)))
        self.assertTrue(self.g.pendiente_de_subir(estado(errores=1)))

    def test_motivos(self):
        self.assertEqual(self.g.motivos_bloqueo(estado()), [])
        self.assertEqual(len(self.g.motivos_bloqueo(estado(subidas=2, procesos=["nautilus"]))), 2)
        self.assertEqual(len(self.g.motivos_bloqueo(estado(rc=False))), 1)  # active but no rc

    def test_texto_estado(self):
        self.assertEqual(self.g.texto_estado(estado()), "Up to date")
        self.assertTrue(self.g.texto_estado(estado(montada=False)).startswith("Not mounted"))
        self.assertIn("Uploading 2", self.g.texto_estado(estado(subidas=2)))

    def test_global(self):
        self.assertEqual(self.g.estado_global([])[0], "ok")
        self.assertEqual(self.g.estado_global([estado(nivel="sync")])[0], "sync")
        self.assertEqual(self.g.estado_global([estado(nivel="sync"), estado(nivel="error")])[0], "error")


class TestRegistroRclone(Base):
    def test_duplicados(self):
        lineas = ["ERROR : fotos/2020/a.jpg: duplicate normalized names detected - skipping",
                  "INFO  : otra cosa", "ERROR : b.jpg: duplicate normalized names detected - skipping"]
        self.assertEqual(self.g.carpetas_con_duplicados(lineas), {"fotos/2020", ""})

    def test_autorizacion(self):
        self.assertTrue(self.g.hay_error_autorizacion(["oauth2: cannot fetch token: invalid_grant"]))
        self.assertFalse(self.g.hay_error_autorizacion(["INFO : todo bien"]))


class TestConfiguracion(Base):
    def test_cuentas_ida_y_vuelta(self):
        self.g.guardar_cuentas([("a", "a@x.com"), ("b", "b@x.com")])
        self.assertEqual(self.g.leer_cuentas(), [("a", "a@x.com"), ("b", "b@x.com")])
        self.assertEqual(self.g.resolver("b@x.com"), ("b", "b@x.com"))
        self.assertIsNone(self.g.resolver("zzz"))

    def test_renombrar_remoto(self):
        with open(self.g.RCLONE_CONF, "w") as f:
            f.write("[gdrive-nueva]\ntype = drive\ntoken = T\n\n[otro]\ntype = local\n")
        self.g.renombrar_remoto("gdrive-nueva", "pablo")
        txt = open(self.g.RCLONE_CONF).read()
        self.assertIn("[pablo]\ntype = drive", txt)
        self.assertIn("[otro]", txt)
        self.assertNotIn("gdrive-nueva", txt)
        self.assertEqual(oct(os.stat(self.g.RCLONE_CONF).st_mode & 0o777), "0o600")
        with self.assertRaises(self.g.Fallo):
            self.g.renombrar_remoto("no-existe", "x")

    def test_quitar_cliente_de_conf(self):
        os.makedirs(self.g.CFG_DIR)
        self.g._escribir_cliente("ID", "SEC")
        self.g.guardar_cuentas([("a", "a@x.com")])
        with open(self.g.RCLONE_CONF, "w") as f:
            f.write("[a]\ntype = drive\nclient_id = ID\nclient_secret = SEC\ntoken = T\n\n"
                    "[ajeno]\ntype = drive\nclient_id = OTRO\n")
        self.g.quitar_cliente_de_conf()
        txt = open(self.g.RCLONE_CONF).read()
        self.assertNotIn("client_secret", txt)
        self.assertIn("token = T", txt)
        self.assertIn("client_id = OTRO", txt)  # remotes that are not gdrive's are left alone

    def test_cliente_permisos(self):
        self.g._escribir_cliente("ID", "SEC")
        self.assertEqual(oct(os.stat(self.g.CLIENTE).st_mode & 0o777), "0o600")
        self.assertEqual(self.g._leer_cliente(), ("ID", "SEC"))

    def test_plantilla_del_repo(self):
        with open(os.path.join(RAIZ, "rclone-drive@.service"), encoding="utf-8") as f:
            t = f.read()
        self.assertIn("EnvironmentFile=%h/.config/gdrive-cuentas/cliente.env", t)
        self.assertIn("--rc-addr unix://%t/rclone-drive-%i.sock", t)
        self.assertNotIn("client_secret", t.lower())


class TestSucios(Base):
    def test_contar(self):
        import json
        d = os.path.join(self.tmp.name, "meta", "x")
        os.makedirs(d)
        for n, sucio in (("a", True), ("b", False)):
            with open(os.path.join(d, n), "w") as f:
                json.dump({"Dirty": sucio}, f)
        with open(os.path.join(d, "roto"), "w") as f:
            f.write("not json")
        self.assertEqual(self.g.contar_sucios(os.path.join(self.tmp.name, "meta")), 1)


class TestPapelera(Base):
    def setUp(self):
        super().setUp()
        self.nombre = f".Trash-{os.getuid()}"
        self.montaje = self.g.ruta_cuenta("a")
        self.files = os.path.join(self.montaje, self.nombre, "files")
        os.makedirs(self.files)
        os.makedirs(os.path.join(self.montaje, self.nombre, "info"))
        self.llamadas = []
        self.p = self.g.Papelera(purgar=lambda r, permanente=False: (self.llamadas.append((r, permanente)) or True, ""))

    def test_espera_a_que_este_estable(self):
        open(os.path.join(self.files, "x.txt"), "w").close()
        self.assertEqual(self.p.revisar("a", 0), 0)       # first sight: GNOME may still be moving things
        self.assertTrue(os.path.exists(os.path.join(self.files, "x.txt")))
        self.assertEqual(self.p.revisar("a", 3), 1)       # same list again: act
        self.assertFalse(os.path.exists(os.path.join(self.files, "x.txt")))

    def test_carpeta_se_purga_como_unidad(self):
        os.makedirs(os.path.join(self.files, "dir"))
        self.p.revisar("a", 0)
        self.p.revisar("a", 3)
        self.assertEqual(self.llamadas, [(f"a:{self.nombre}/files/dir", False)])

    def test_no_repite_el_mismo_elemento(self):
        os.makedirs(os.path.join(self.files, "dir"))   # the fake purge leaves it listed, like a stale view
        for t in (0, 3, 6, 9):
            self.p.revisar("a", t)
        carpetas = [c for c in self.llamadas if not c[1]]
        self.assertEqual(len(carpetas), 1)

    def test_vista_atrasada_no_impide_quitar_la_carpeta_vacia(self):
        """The mount may keep listing an item that was already sent; .Trash must still be removed."""
        os.makedirs(os.path.join(self.files, "dir"))
        for t in (0, 3, 6, 40, 45):
            self.p.revisar("a", t)
        self.assertIn((f"a:{self.nombre}", True), self.llamadas)

    def test_ya_no_existe_no_es_error(self):
        p = self.g.Papelera(purgar=lambda r, permanente=False: (True, ""))
        open(os.path.join(self.files, "x"), "w").close()
        p.revisar("a", 0)
        os.remove(os.path.join(self.files, "x"))     # it vanished between listing and removing
        self.assertEqual(p._enviar("a", self.nombre, "x", os.path.join(self.files, "x")), False)

    def test_quita_la_carpeta_vacia_tras_un_rato(self):
        self.p.revisar("a", 0)
        self.p.revisar("a", 20)
        self.assertEqual(self.llamadas, [])
        self.p.revisar("a", 31)
        self.assertEqual(self.llamadas, [(f"a:{self.nombre}", True)])
        self.p.revisar("a", 40)  # not again right away
        self.assertEqual(len(self.llamadas), 1)

    def test_nueva_basura_reinicia_la_espera(self):
        self.p.revisar("a", 0)
        open(os.path.join(self.files, "y"), "w").close()
        self.p.revisar("a", 25)
        self.p.revisar("a", 28)  # acts: file removed
        self.p.revisar("a", 40)  # empty again, the wait starts over
        self.assertEqual(self.llamadas, [])

    def test_continua_tras_interrupcion(self):
        """A new instance (the icon was restarted) finds the leftovers and finishes the job."""
        for n in ("a.txt", "b.txt"):
            open(os.path.join(self.files, n), "w").close()
        nueva = self.g.Papelera(purgar=lambda r, permanente=False: (True, ""))
        nueva.revisar("a", 0)
        self.assertEqual(nueva.revisar("a", 3), 2)
        self.assertEqual(os.listdir(self.files), [])

    def test_purge_de_algo_que_ya_no_existe_es_exito(self):
        import types
        casos = [(3, ""), (1, "failed to remove directories: stat /x: no such file or directory"),
                 (1, "directory not found")]
        for codigo, texto in casos:
            self.g.sh = lambda *a, c=codigo, e=texto, **k: types.SimpleNamespace(returncode=c, stdout="", stderr=e)
            self.assertTrue(self.g.Papelera._purgar("a:x")[0], (codigo, texto))
        self.g.sh = lambda *a, **k: types.SimpleNamespace(returncode=1, stdout="", stderr="permission denied")
        self.assertFalse(self.g.Papelera._purgar("a:x")[0])

    def test_un_error_al_listar_no_se_toma_por_carpeta_vacia(self):
        """A failed listing must never lead to the permanent removal of .Trash-<uid>."""
        import errno
        original = os.listdir

        def roto(ruta):
            if ruta.endswith("files"):
                raise OSError(errno.EIO, "Input/output error")
            return original(ruta)
        os.listdir = roto
        try:
            for t in (0, 40, 80, 120):
                self.assertEqual(self.p.revisar("a", t), 0)
        finally:
            os.listdir = original
        self.assertEqual(self.llamadas, [])

    def test_sin_carpeta_no_hace_nada(self):
        import shutil
        shutil.rmtree(os.path.join(self.montaje, self.nombre))
        self.assertEqual(self.p.revisar("a", 0), 0)
        self.assertEqual(self.llamadas, [])


if __name__ == "__main__":
    unittest.main()
