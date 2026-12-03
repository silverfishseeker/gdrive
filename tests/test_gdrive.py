"""Pruebas de las partes puras de gdrive. Ejecutar: python3 -m unittest discover -s tests"""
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
        self.assertEqual(len(self.g.motivos_bloqueo(estado(rc=False))), 1)  # activo pero sin rc

    def test_texto_estado(self):
        self.assertEqual(self.g.texto_estado(estado()), "Al día")
        self.assertTrue(self.g.texto_estado(estado(montada=False)).startswith("No montada"))
        self.assertIn("Subiendo 2", self.g.texto_estado(estado(subidas=2)))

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
        self.assertIn("client_id = OTRO", txt)  # remotos que no son de gdrive no se tocan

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
            f.write("no es json")
        self.assertEqual(self.g.contar_sucios(os.path.join(self.tmp.name, "meta")), 1)


if __name__ == "__main__":
    unittest.main()
